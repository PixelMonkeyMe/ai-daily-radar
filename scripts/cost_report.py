#!/usr/bin/env python3
"""按日汇总 LLM 用量与估算成本。用法：python scripts/cost_report.py [天数，默认3]"""
import glob
import json
import os
import sys

PRICE = {  # 元 / 百万 token（未确认的留 None，只统计不折算）
    "qwen3.7-plus":   {"in": 1.6, "out": 6.4,  "reasoning": 6.4},
    "qwen3.8-flash":  {"in": 0.8, "out": 2.7,  "reasoning": 2.7},
    "kimi-k3.1-pro":  {"in": None, "out": None, "reasoning": None},
    # DeepSeek Flash 官网价：输入(未命中) 空闲1/高峰2，输出 空闲4/高峰8，缓存命中 空闲0.02/高峰0.04
    # 日报 cron = 00:00 UTC = 北京 08:00，落在空闲时段内 → 按空闲计价
    "deepseek-flash": {"in": 1.0, "out": 4.0, "reasoning": 4.0, "cached": 0.02},
}


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    files = sorted(glob.glob("data/reports/*.json"))[-n:]
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        u = d.get("llm_usage") or {}
        if not u:
            print("%s  无 llm_usage（改造前）" % d["date"])
            continue
        print("%s  %d 条" % (d["date"], len(d.get("items", []))))
        total = 0.0
        unknown = []
        for role, rows in u.items():
            for r in (rows if isinstance(rows, list) else [rows]):
                m = r.get("model", "?")
                p = PRICE.get(m, {})
                cost = 0.0
                for k, w in (("in", 1e-6), ("out", 1e-6), ("reasoning", 1e-6), ("cached", 1e-6)):
                    v = r.get(k) or 0
                    if p.get(k) is None:
                        if v:
                            unknown.append(m)
                    else:
                        cost += v * p[k] * w
                total += cost
                print("   %-9s %-16s in=%-6s out=%-6s rsn=%-6s ≈¥%.4f"
                      % (role, m, r.get("in", 0), r.get("out", 0), r.get("reasoning", 0), cost))
        if unknown:
            print("   ⚠️ 单价未知，未折算：%s" % ", ".join(sorted(set(unknown))))
        print("   合计 ≈ ¥%.4f\n" % total)


if __name__ == "__main__":
    main()
