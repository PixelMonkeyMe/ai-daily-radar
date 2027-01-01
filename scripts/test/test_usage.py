#!/usr/bin/env python3
"""用量记账：每次调用都要落账，综合那一次不能漏（这是旧的失真根源）。"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize as S  # noqa: E402


class TestUsageAccounting(unittest.TestCase):
    def setUp(self):
        S._CALLS.clear()

    def test_records_reasoning_and_cached(self):
        S._record_call("qwen", {"model": "m1"},
                       {"prompt_tokens": 100, "completion_tokens": 40,
                        "completion_tokens_details": {"reasoning_tokens": 7},
                        "prompt_tokens_details": {"cached_tokens": 3}})
        c = S._CALLS[0]
        self.assertEqual((c["in"], c["out"], c["reasoning"], c["cached"]),
                         (100, 40, 7, 3))

    def test_missing_fields_default_to_zero(self):
        S._record_call("deepseek", {}, {})
        self.assertEqual(S._CALLS[0]["in"], 0)
        self.assertEqual(S._CALLS[0]["model"], "deepseek")   # 缺 model 时用 role 兜底

    def test_summary_by_role(self):
        S._record_call("qwen", {"model": "q"}, {"prompt_tokens": 10, "completion_tokens": 5})
        S._record_call("deepseek", {"model": "d"}, {"prompt_tokens": 20, "completion_tokens": 6})
        S._record_call("deepseek", {"model": "d"}, {"prompt_tokens": 30, "completion_tokens": 7})
        u = S.usage_summary()
        self.assertEqual(u["by_role"]["deepseek"]["calls"], 2)
        self.assertEqual(u["by_role"]["deepseek"]["in"], 50)
        self.assertEqual(u["totals"]["in"], 60)
        self.assertEqual(u["totals"]["calls"], 3)

    def test_reasoning_counted_separately_not_double(self):
        # reasoning 已包含在 completion_tokens 里，汇总时单列，不能悄悄加进 out
        S._record_call("kimi", {"model": "k"},
                       {"prompt_tokens": 5, "completion_tokens": 100,
                        "completion_tokens_details": {"reasoning_tokens": 80}})
        u = S.usage_summary()
        self.assertEqual(u["totals"]["out"], 100)
        self.assertEqual(u["totals"]["reasoning"], 80)


class TestUsageInReport(unittest.TestCase):
    def test_main_writes_llm_usage(self):
        import json
        import tempfile
        tmp = tempfile.mkdtemp()
        raw_path = os.path.join(tmp, "raw.json")
        with open(raw_path, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": "2026-12-01 08:00 (北京时间)", "items": [
                {"title": "t1", "url": "u1", "source": "s",
                 "description": "这是一个足够长的描述，用于走完整流程而不是被判薄依据。" * 2,
                 "extra": ""}]}, f, ensure_ascii=False)

        def fake_post(url, key, payload, label="api"):
            S._record_call(label, payload, {"prompt_tokens": 100, "completion_tokens": 50})
            system = payload["messages"][0]["content"] if payload["messages"][0].get("role") == "system" else ""
            if system.startswith(S.KIMI_SCORE_PROMPT):
                return [{"title": "t1", "url": "u1", "importance": 3, "maturity": "B"}]
            if "overview" in system or "今日总结" in system:
                return {"overview": "o", "conclusions": ["c"], "top_picks": [],
                        "industry_use": "i", "risks": "r"}
            return [{"title": "t1", "url": "u1", "source": "s", "brief": "b", "what": "w",
                     "industry_use": "x", "capability": "c", "assessment": "a", "risk": "r"}]

        orig = (S.RAW, S.OUT_DIR, S._post_json, S.QWEN_API_KEY,
                S.DEEPSEEK_API_KEY, S.KIMI_API_KEY, S.LLM_PROVIDER)
        S.RAW, S.OUT_DIR, S._post_json = raw_path, os.path.join(tmp, "reports"), fake_post
        S.QWEN_API_KEY, S.DEEPSEEK_API_KEY, S.KIMI_API_KEY, S.LLM_PROVIDER = "q", "d", "", ""
        try:
            S.main()
        finally:
            (S.RAW, S.OUT_DIR, S._post_json, S.QWEN_API_KEY,
             S.DEEPSEEK_API_KEY, S.KIMI_API_KEY, S.LLM_PROVIDER) = orig

        with open(os.path.join(tmp, "reports", "2026-12-01.json"), encoding="utf-8") as f:
            rep = json.load(f)
        u = rep["llm_usage"]
        self.assertEqual(u["totals"]["calls"], 3)          # 摘要 + 评分 + 综合
        roles = {c["role"] for c in u["calls"]}
        self.assertIn("qwen", roles)
        self.assertIn("deepseek", roles)                   # 综合也记上了


if __name__ == "__main__":
    unittest.main(verbosity=2)
