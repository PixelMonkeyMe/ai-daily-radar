#!/usr/bin/env python3
"""收藏条目：否定性断言核验 + 置信度分档。

只读 Supabase（不写库、不改收藏、不动 URL）：结果写到
  docs/fav_confidence.json —— 收藏页按 url 查询后展示细线小字
  stdout 的 markdown —— 由 workflow 开 Issue 给用户看
"""
import glob
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import summarize as S  # noqa: E402
from fetch_grounding import resolve  # noqa: E402

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SUPABASE = "https://bvhzexdluniqdwmsxaxw.supabase.co/rest/v1/favorites"
OUT_JSON = os.path.join(BASE, "docs", "fav_confidence.json")

# 收藏页的置信度是「现在能不能查到依据」，不是「当时核实过」——
# 文案必须带上「现」，否则会让人误以为这条被核验过。
CONF_LABEL = {
    "high": "依据可查：高 · 现能查到来源",
    "medium": "依据可查：中 · 现只查到部分",
    "low": "依据可查：低 · 现查不到来源",
}
FIELDS = ("brief", "what", "industry_use", "capability", "assessment", "risk")


def fetch_favorites():
    key = (os.environ.get("SUPABASE_SERVICE_KEY") or "").strip()
    if not key or key.startswith("${"):
        print("缺少 SUPABASE_SERVICE_KEY（需在 Actions 里跑）", file=sys.stderr)
        return []
    cols = "url,title,source,date,brief,what,industry_use,capability,assessment,risk,importance"
    req = urllib.request.Request(
        SUPABASE + "?select=" + cols + "&limit=2000",
        headers={"apikey": key, "Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def report_index():
    """url -> 报告里的条目（只为拿 description / grounded）"""
    idx = {}
    for f in sorted(glob.glob(os.path.join(BASE, "data", "reports", "*.json"))):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        for it in d.get("items", []):
            u = it.get("url")
            if u and u not in idx:
                idx[u] = it
    return idx


def _sentence_hit(text, pattern):
    """返回原文里命中的那句话（给用户看「它到底写了什么」）"""
    for sent in re.split(r"(?<=[。；;！!？?])", text or ""):
        if pattern.search(sent):
            return sent.strip()
    return ""


def main():
    favs = fetch_favorites()
    if not favs:
        return 1
    idx = report_index()
    print("收藏 %d 条，报告索引 %d 条" % (len(favs), len(idx)), file=sys.stderr)

    try:
        budget = max(1, int(os.environ.get("FAV_VERIFY_CAP", "60")))
    except ValueError:
        budget = 60
    deadline = time.time() + 300
    out, wrong, timed, unresolved, lows = {}, [], [], [], []
    tiers = {"high": 0, "medium": 0, "low": 0}

    from concurrent.futures import ThreadPoolExecutor

    need = [f.get("url") for f in favs
            if f.get("url") and not f["url"].startswith("summary://")
            and not (idx.get(f["url"], {}).get("description") or "").strip()]
    grounded = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for u, g in zip(need, pool.map(lambda u: resolve({"url": u}), need)):
            grounded[u] = g
    print("现取依据 %d 条（并发 4）" % len(need), file=sys.stderr)

    via_stat = {}
    low_reason = {}
    skipped_summary = 0
    for f in favs:
        url = f.get("url") or ""
        if not url:
            continue
        if url.startswith("summary://"):
            skipped_summary += 1        # 「今日总结」不是条目，不参与分档
            continue
        item = idx.get(url, {})
        desc = (item.get("description") or "").strip()
        via = "report"
        # 依据：历史报告多半没落盘 description，只能现取（和审计同一套取法）
        if not desc:
            g = grounded.get(url) or {}
            via = g.get("via", "error")
            desc = (g.get("summary") or "").strip()
            via_stat[via] = via_stat.get(via, 0) + 1
        thin = S.is_thin_evidence(desc)
        body = " ".join(str(f.get(k) or "") for k in FIELDS)
        time_hit = bool(S.TIME_CLAIM.search(body))
        denial_hit = bool(S.DENIAL_CLAIM.search(body))

        status = ""
        note = ""
        source = ""
        if denial_hit and budget > 0 and time.time() < deadline:
            budget -= 1
            try:
                r = S.verify_item({"title": f.get("title", ""),
                                   "description": desc,
                                   "source": f.get("source", "")})
                status = r.get("status", "unchecked")
                origin = r.get("origin") or "probe"
                source = r.get("source", "") or "" if origin == "map" else ""
                if status == "found":
                    note = "官方页面命中「%s」" % r.get("evidence", "")
                elif status == "none":
                    note = "已查 %s 个官方页面未找到" % (r.get("checked") or 1)
                elif status == "unmapped":
                    note = "厂商未收录于官方来源表"
            except Exception as e:
                status, note = "unchecked", "核验异常"
                print("核验异常 %s: %s" % (url[:60], e), file=sys.stderr)

        if thin or (denial_hit and status != "found"):
            conf = "low"
        elif denial_hit or time_hit:
            conf = "medium"
        else:
            conf = "high"
        tiers[conf] += 1
        if conf == "low":
            reason = ("取不到依据" if via in ("none", "error", "") else "依据过薄/未核实")
            low_reason[reason] = low_reason.get(reason, 0) + 1
            if len(lows) < 10:
                lows.append((f, via))
        # 逐句出处：只对有原文可核的条目做；原文缺失时单独标「无原文可核」
        prov = {"status": "no_evidence", "unsourced": []}
        if len(desc) >= S._PROVENANCE_MIN_DESC:
            bad = []
            for fld in ("industry_use", "what", "capability", "assessment"):
                for sent in S._split_sentences(f.get(fld) or ""):
                    if len(re.sub(r"\W", "", sent)) < 8:
                        continue
                    r = S.sentence_provenance(sent, desc, f.get("extra") or "")
                    if r["level"] == "unsourced" and r["missing"]:
                        bad.append({"field": fld, "sentence": sent[:90],
                                    "missing": r["missing"][:3],
                                    "fragment": r["fragment"]})
            prov = {"status": "checked", "unsourced": bad[:3]}

        unsupported = S.unsupported_assertions(f)
        out[url] = {"level": conf, "label": CONF_LABEL[conf],
                    "status": status, "note": note, "source": source,
                    "probe_url": (r.get("source", "") if status == "found"
                                  and origin != "map" else ""),
                    "unverified_claim": unsupported[0][1] if unsupported else "",
                    "claim_label": (S.claim_label(unsupported[0][1])
                                    if unsupported else ""),
                    "provenance": prov}

        if status == "found":
            wrong.append((f, _sentence_hit(body, S.DENIAL_CLAIM), note, source))
        elif time_hit:
            timed.append((f, _sentence_hit(body, S.TIME_CLAIM)))
        elif denial_hit:
            unresolved.append((f, _sentence_hit(body, S.DENIAL_CLAIM), note))

    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=1)

    # ── 给用户看的清单（只在 Issue 里出现，不改报告） ──
    print("## 依据从哪来（现取，%d 条）\n" % len(out))
    print("| 来源 | 条数 |\n|---|---|")
    for k, v in sorted(via_stat.items(), key=lambda kv: -kv[1]):
        print("| %s | %d |" % (k, v))
    print()

    if skipped_summary:
        print("（另有 %d 条「今日总结」收藏，不是条目，不参与分档）\n" % skipped_summary)
    print("## 置信度分档（%d 条收藏）\n" % len(out))
    print("| 档位 | 条数 |\n|---|---|")
    for k in ("high", "medium", "low"):
        print("| %s | %d |" % (CONF_LABEL[k], tiers[k]))
    print()

    print("## A. 核验后发现「确实说错了」的条目（%d 条）\n" % len(wrong))
    if not wrong:
        print("_没有条目被证伪。_\n")
    for f, sent, note, source in wrong:
        host = source.split("/")[2] if "://" in source else source
        print("### %s" % (f.get("title") or "")[:70])
        print("- 原文断言：`%s`" % (sent or "(见条目正文)"))
        print("- 核验结果：官方页面确认该产品存在 → **原断言错误**")
        print("- 证据：%s（%s）" % (note, host))
        print("- 官方链接：%s" % source)
        print("- 建议：删除「未发布/不存在」类结论，改为「据 %s 官方页面，该产品已发布」\n" % host)

    print("## B. 时间类判断（一律错误，%d 条）\n" % len(timed))
    print("> 依据是模型的训练截止时间，不是事实。这类判断已被流水线无条件删除。\n")
    for f, sent in timed[:12]:
        print("- **%s** — `%s`" % ((f.get("title") or "")[:60], sent or "(时间类断言)"))
    if len(timed) > 12:
        print("- ……还有 %d 条" % (len(timed) - 12))
    print()

    if low_reason:
        print("低置信的原因：" + "、".join("%s %d 条" % (k, v)
                                          for k, v in low_reason.items()) + "\n")
        for f, via in lows[:10]:
            print("- **%s**（来源 %s）" % ((f.get("title") or "")[:58], via))
        if len(lows) > 10:
            print("- ……还有若干")
        print()

    print("## C. 查了但没查到的（%d 条，不改原文，标为低置信）\n" % len(unresolved))
    for f, sent, note in unresolved[:12]:
        print("- **%s** — `%s`（%s）" % ((f.get("title") or "")[:60], sent or "-", note))
    if len(unresolved) > 12:
        print("- ……还有 %d 条" % (len(unresolved) - 12))
    print("\n_找不到只能说明没找到，不能据此认定「不存在」。_")
    return 0


if __name__ == "__main__":
    sys.exit(main())
