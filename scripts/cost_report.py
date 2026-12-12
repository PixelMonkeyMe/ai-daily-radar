#!/usr/bin/env python3
"""按日汇总 LLM 用量与估算成本。用法：python scripts/cost_report.py [天数，默认3]

DeepSeek 分时段计价，所以必须知道「这一期是什么时候跑的」——取自报告里的 fetched_at。
历史教训：原脚本默认 cron 08:00 落在空闲段，但免费版调度实际会被推迟到下午甚至深夜，
按空闲价折算会低估；同时旧版把 llm_usage 的 by_role / totals 也当成调用逐条累加，
打印出一堆 "?" 行（不重复计费，但会误报「单价未知」）。
"""
import glob
import json
import sys

# 元 / 百万 token（None = 单价未确认，只统计不折算）
PRICE = {
    "qwen3.7-plus":   {"in": 1.6, "out": 6.4, "reasoning": 6.4},
    "qwen3.8-flash":  {"in": 0.8, "out": 2.7, "reasoning": 2.7},
    "kimi-k3.1-pro":  {"in": None, "out": None, "reasoning": None},
}

# DeepSeek Flash 官网价：输入 空闲1/高峰2，输出 空闲4/高峰8，缓存命中 空闲0.02/高峰0.04
DEEPSEEK_TIERS = {
    "offpeak": {"in": 1.0, "out": 4.0, "reasoning": 4.0, "cached": 0.02},
    "peak":    {"in": 2.0, "out": 8.0, "reasoning": 8.0, "cached": 0.04},
}
TIERED = {"deepseek-flash": DEEPSEEK_TIERS}

# 官网空闲时段（北京时间，左闭右开）。改价窗口只改这一处。
OFFPEAK_WINDOW = ((0, 30), (8, 30))

TIER_LABEL = {"offpeak": "空闲", "peak": "高峰"}


def parse_fetched(text):
    """'2026-12-13 06:40 (北京时间)' -> (6, 40)；解析不了返回 None"""
    try:
        hhmm = str(text).split(" ")[1]
        h, m = hhmm.split(":")[:2]
        return int(h), int(m)
    except Exception:
        return None


def in_offpeak(hm):
    if hm is None:
        return None
    t = hm[0] * 60 + hm[1]
    start = OFFPEAK_WINDOW[0][0] * 60 + OFFPEAK_WINDOW[0][1]
    end = OFFPEAK_WINDOW[1][0] * 60 + OFFPEAK_WINDOW[1][1]
    return start <= t < end


def price_of(model, tier):
    if model in TIERED:
        return TIERED[model][tier]
    return PRICE.get(model, {})


def cost_of(call, price):
    """返回 (费用, 是否有因单价缺失而未折算的 token)"""
    total, missing = 0.0, False
    for k in ("in", "out", "reasoning", "cached"):
        v = call.get(k) or 0
        p = price.get(k)
        if p is None:
            if v:
                missing = True
        else:
            total += v * p * 1e-6
    return total, missing


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    files = sorted(glob.glob("data/reports/*.json"))[-n:]
    for f in files:
        d = json.load(open(f, encoding="utf-8"))
        u = d.get("llm_usage") or {}
        calls = u.get("calls") or []
        if not calls:
            print("%s  无 llm_usage（改造前或未生成）\n" % d.get("date"))
            continue

        hm = parse_fetched(d.get("fetched_at"))
        off = in_offpeak(hm)
        tier = "offpeak" if off else "peak"
        tier_note = ("%s → %s段计价" % (d.get("fetched_at"), TIER_LABEL[tier])
                     if off is not None else "执行时段未知 → 按高峰段保守估计")
        print("%s  %d 条  %s" % (d.get("date"), len(d.get("items", [])), tier_note))

        total, other, unknown = 0.0, 0.0, []
        for c in calls:
            m = c.get("model", "?")
            use = price_of(m, tier)
            alt = price_of(m, "offpeak" if tier == "peak" else "peak")
            cost, miss = cost_of(c, use)
            total += cost
            other += cost_of(c, alt)[0]
            if miss:
                unknown.append(m)
            print("   %-9s %-16s in=%-6s out=%-6s rsn=%-6s ≈¥%.4f"
                  % (c.get("role", "?"), m, c.get("in", 0), c.get("out", 0),
                     c.get("reasoning", 0), cost))

        if unknown:
            print("   ⚠️ 单价未确认，未折算：%s" % ", ".join(sorted(set(unknown))))
        label = TIER_LABEL[tier] if off is not None else "高峰(保守)"
        print("   合计 ≈ ¥%.4f（按%s价；若按%s价则 ¥%.4f）\n"
              % (total, label, "高峰" if tier == "offpeak" else "空闲", other))


if __name__ == "__main__":
    main()
