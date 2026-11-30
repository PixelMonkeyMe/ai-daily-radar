#!/usr/bin/env python3
"""审计历史报告：重新取依据，和已生成的解读做一致性比对。不烧 LLM。

用法：python scripts/audit_reports.py [期数，默认 5]
输出：矛盾 / 无依据 / 无法取依据 三类清单
"""
import glob
import json
import os
import sys
import urllib.parse
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_grounding import resolve  # noqa: E402


def _host(url):
    h = urllib.parse.urlparse(url or "").netloc
    return h[4:] if h.startswith("www.") else h


def _coverage(via, dead_urls):
    """打印「依据从哪来」+「还差哪些站」，用来判断盲区有没有缩小。"""
    total = sum(via.values())
    api = via.get("github_api", 0) + via.get("hf_api", 0) + via.get("hn_api", 0)
    art = via.get("article_html", 0)
    none = via.get("none", 0)
    covered = api + art
    print("  依据覆盖率   : %d/%d = %.0f%%（官方 API %d · 网页正文 %d · 取不到 %d）"
          % (covered, total, 100.0 * covered / total if total else 0, api, art, none))
    if none:
        hosts = Counter(_host(u) for u in dead_urls)
        print("  仍取不到依据的站点: " +
              " · ".join("%s %d" % (h, n) for h, n in hosts.most_common(6)))
        # 大头之外的单条失败通常是已删除页面，列出便于核实
        big = hosts.most_common(1)[0][0]
        odd = [u for u in dead_urls if _host(u) != big][:5]
        for u in odd:
            print("    · " + u[:96])

# 领域词：源里有、解读里却是另一类，说明跑偏
DOMAIN = {
    "video": ["video", "text-to-video", "视频"],
    "image": ["image", "text-to-image", "图像", "图片"],
    "audio": ["audio", "speech", "语音", "音频"],
    "text": ["text-generation", "llm", "language-model", "语言模型", "文本生成"],
}


def buckets(s):
    s = (s or "").lower()
    return {k for k, ws in DOMAIN.items() if any(w in s for w in ws)}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "5"
    if mode == "--all":
        files = sorted(glob.glob("data/reports/*.json"))
    elif mode == "--urls" and len(sys.argv) > 2:
        # 审计指定 url 清单（如收藏夹），格式 [{"url":..., "title":...}]
        urls = json.load(open(sys.argv[2], encoding="utf-8"))
        _audit_urls(urls)
        return
    else:
        files = sorted(glob.glob("data/reports/*.json"))[-int(mode):]
    stat = {"total": 0, "conflict": [], "noground": [], "unfetchable": [], "ok": 0,
            "via": Counter()}
    dead = []
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        for it in d.get("items", []):
            url = it.get("url") or ""
            if not url:
                continue
            stat["total"] += 1
            g = resolve({"url": url})
            stat["via"][g["via"]] += 1
            if g["via"] == "none":
                dead.append(url)
                stat["unfetchable"].append((d["date"], it.get("title", "")[:34], url))
                continue
            src_b = buckets(g["summary"])
            gen_b = buckets((it.get("what") or "") + " " + (it.get("brief") or ""))
            if not src_b:
                stat["noground"].append((d["date"], it.get("title", "")[:34], g["via"]))
            elif gen_b and not (src_b & gen_b):
                stat["conflict"].append((d["date"], it.get("title", "")[:34],
                                         ",".join(sorted(src_b)), ",".join(sorted(gen_b)),
                                         g["summary"][:60]))
            else:
                stat["ok"] += 1

    print("审计 %d 期 · 共 %d 条" % (len(files), stat["total"]))
    print("  一致 / 无冲突 : %d" % stat["ok"])
    print("  ⚠️ 类别矛盾   : %d" % len(stat["conflict"]))
    print("  ❔ 依据无领域信息: %d" % len(stat["noground"]))
    print("  ❌ 取不到依据  : %d" % len(stat["unfetchable"]))
    _coverage(stat["via"], dead)
    if stat["conflict"]:
        print("\n【类别矛盾】源说 A、解读说 B")
        for d, t, sb, gb, s in stat["conflict"][:12]:
            print("  %s %-34s 源=%s 生成=%s" % (d, t, sb, gb))
            print("      依据: " + s)
    if stat["unfetchable"]:
        print("\n【取不到依据】(HF 本机不通，需在 Actions 复核)")
        for d, t, u in stat["unfetchable"][:6]:
            print("  %s %-34s %s" % (d, t, u[:60]))


def _audit_urls(urls):
    """比对收藏条目的「源描述」与「已生成解读」。需与报告 join（收藏表没有正文）。"""
    gen = {}
    for f in glob.glob("data/reports/*.json"):
        d = json.load(open(f, encoding="utf-8"))
        for it in d.get("items", []):
            if it.get("url"):
                gen[it["url"]] = (it.get("what") or "") + " " + (it.get("brief") or "")

    c = {"total": 0, "conflict": [], "agree": 0, "noground": 0,
         "unfetchable": [], "not_in_report": 0, "with_note": 0, "omit": [],
         "via": Counter()}
    dead = []
    for it in urls:
        c["total"] += 1
        if it.get("has_note"):
            c["with_note"] += 1
        u = it.get("url") or ""
        if u not in gen:
            c["not_in_report"] += 1
            continue
        g = resolve({"url": u})
        c["via"][g["via"]] += 1
        if g["via"] == "none":
            c["unfetchable"].append(it.get("title", "")[:40])
            dead.append(u)
            continue
        sb, gb = buckets(g["summary"]), buckets(gen[u])
        row = (it.get("title", "")[:38], ",".join(sorted(sb)),
               ",".join(sorted(gb)), g["summary"][:70], bool(it.get("has_note")))
        if not sb:
            c["noground"] += 1
        elif not gb:
            c["agree"] += 1
        elif not (sb & gb) or (gb - sb):
            c["conflict"].append(row)          # P0 编造：生成了源里没有的领域
        elif sb - gb:
            c["omit"].append(row)              # P1 遗漏：生成是源的真子集
        else:
            c["agree"] += 1

    print("收藏审计 %d 条（其中带备注 %d）" % (c["total"], c["with_note"]))
    print("  可比对且一致 : %d" % c["agree"])
    print("  P0 编造(源无此领域): %d" % len(c["conflict"]))
    print("  P1 遗漏(少说了)   : %d" % len(c["omit"]))
    print("  ❔ 依据无领域信息: %d" % c["noground"])
    print("  ❌ 取不到依据  : %d" % len(c["unfetchable"]))
    print("  ➖ 不在任何报告里: %d" % c["not_in_report"])
    _coverage(c["via"], dead)
    for label, rows in (("【P0 编造】", c["conflict"]), ("【P1 遗漏】", c["omit"])):
        if not rows:
            continue
        print(chr(10) + label + "★ = 这条你写过备注")
        for t, sb2, gb2, src2, note in rows[:15]:
            print("  %s %-38s 源=%s 生成=%s" % ("★" if note else " ", t, sb2, gb2))
            print("      依据: " + src2)


if __name__ == "__main__":
    main()
