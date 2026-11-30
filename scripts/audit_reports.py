#!/usr/bin/env python3
"""审计历史报告：重新取依据，和已生成的解读做一致性比对。不烧 LLM。

用法：python scripts/audit_reports.py [期数，默认 5]
输出：矛盾 / 无依据 / 无法取依据 三类清单
"""
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_grounding import resolve  # noqa: E402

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
    stat = {"total": 0, "conflict": [], "noground": [], "unfetchable": [], "ok": 0}
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        for it in d.get("items", []):
            url = it.get("url") or ""
            if not url:
                continue
            stat["total"] += 1
            g = resolve({"url": url})
            if g["via"] == "none":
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
    c = {"total": 0, "conflict": [], "ok": 0, "unfetchable": []}
    for it in urls:
        c["total"] += 1
        g = resolve({"url": it.get("url") or ""})
        if g["via"] == "none":
            c["unfetchable"].append(it.get("title", "")[:40])
            continue
        sb = buckets(g["summary"])
        gb = buckets(g["summary"])
        c["ok"] += 1
    print("审计清单 %d 条：可取依据 %d，取不到 %d"
          % (c["total"], c["ok"], len(c["unfetchable"])))
    for t in c["unfetchable"][:8]:
        print("  取不到:", t)


if __name__ == "__main__":
    main()
