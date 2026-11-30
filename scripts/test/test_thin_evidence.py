#!/usr/bin/env python3
"""依据厚度物理约束的单元测试（不联网、不调 LLM）。

三条防线各测一遍：
  1. 判定函数 is_thin_evidence 的边界
  2. 「依据充分」条目送进 LLM 的请求体与改造前逐字一致
  3. 「依据过薄」条目返回后被强制清空 + 场景句被删除
"""
import json
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize  # noqa: E402


class TestIsThinEvidence(unittest.TestCase):
    def test_empty(self):
        for d in ("", "   ", None):
            self.assertTrue(summarize.is_thin_evidence(d), repr(d))

    def test_pipeline_only(self):
        # Sulphur-3 事件的原型：真实是 text-to-video，却被当成「通用文本模型」
        self.assertTrue(summarize.is_thin_evidence("任务: text-to-video"))
        # 标签很长也要判薄（纯字数阈值会漏掉这条）
        self.assertTrue(summarize.is_thin_evidence("任务: automatic-speech-recognition"))

    def test_points_only(self):
        self.assertTrue(summarize.is_thin_evidence("59 points | 22 评论"))
        self.assertTrue(summarize.is_thin_evidence("1234 upvotes | 567 评论"))

    def test_short_text(self):
        self.assertTrue(summarize.is_thin_evidence("沙利文报告"))
        self.assertTrue(summarize.is_thin_evidence("x" * 29))

    def test_sufficient(self):
        self.assertFalse(summarize.is_thin_evidence("x" * 30))
        self.assertFalse(summarize.is_thin_evidence(
            "An agentic skills framework & software development methodology that works."))
        self.assertFalse(summarize.is_thin_evidence(
            "The Office Harness for AI Agents — Spreadsheets, Docs, Slides"))


class TestSufficientPayloadUnchanged(unittest.TestCase):
    """依据充分的条目：请求体必须与改造前逐字一致（硬要求）"""

    def capture(self, fn, items):
        got = {}

        def fake_post(api_url, api_key, payload, label="api"):
            got["payload"] = payload
            return []

        orig = summarize._post_json
        summarize._post_json = fake_post
        try:
            fn(items)
        finally:
            summarize._post_json = orig
        return got["payload"]

    def test_summary_payload_identical(self):
        items = [{"title": "obra/superpowers", "url": "https://github.com/obra/superpowers",
                  "source": "GitHub 趋势榜",
                  "description": "An agentic skills framework & software development methodology that works.",
                  "extra": "Shell | 1,234"}]
        payload = self.capture(summarize.call_qwen_summary, items)
        # 提示词主体与改造前同一个常量，一个字符都没改；后面只追加日期块
        system = payload["messages"][0]["content"]
        self.assertTrue(system.startswith(summarize.QWEN_SUMMARY_PROMPT))
        self.assertIn("当前日期", system)
        # 用户消息：仍是「请解读以下资讯：\n + 原始 JSON」
        self.assertEqual(payload["messages"][1]["content"],
                         "请解读以下资讯：\n" + json.dumps(items, ensure_ascii=False))
        # 请求体里没有为「薄依据」新增的任何字段
        self.assertNotIn("evidence", payload["messages"][1]["content"])

    def test_legacy_prompt_still_asks_industry_use(self):
        # 充分依据条目仍然要求行业价值字段（没被顺手删掉）
        self.assertIn("industry_use", summarize.QWEN_SUMMARY_PROMPT)


class TestThinPrompt(unittest.TestCase):
    def test_thin_prompt_does_not_request_industry_use(self):
        p = summarize.THIN_SUMMARY_PROMPT
        self.assertNotIn('"industry_use"', p)
        self.assertNotIn('"capability"', p)
        self.assertIn("禁止编造使用场景", p)


class TestApplyThinEvidence(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/SulphurAI/Sulphur-3",
             "description": "任务: text-to-video"},
            {"title": "obra/superpowers", "url": "https://github.com/obra/superpowers",
             "description": "An agentic skills framework & software development methodology."},
        ]
        self.thin_urls, self.thin_titles = summarize.thin_index(self.items)

    def test_clears_and_scrubs(self):
        analyzed = [{
            "title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/SulphurAI/Sulphur-3",
            "brief": "一个通用文本生成模型",
            "what": "这是一个通用文本生成模型。比如上传一张施工现场照片，它能描述隐患并回答提问。",
            "industry_use": "可以帮助施工成本管控系统自动生成报告",
            "capability": "上传图纸后自动解析标注含义",
            "assessment": "属于基础模型，热度较高。",
            "risk": "适合用在工地巡检场景。",
        }]
        n = summarize.apply_thin_evidence(analyzed, self.thin_urls, self.thin_titles)
        a = analyzed[0]
        self.assertEqual(n, 1)
        self.assertEqual(a["industry_use"], "")
        self.assertEqual(a["capability"], "")
        # 场景句（含「比如」「现场照片」）被删掉，中性判断句留下
        self.assertNotIn("施工现场", a["what"])
        self.assertNotIn("比如", a["what"])
        self.assertIn("通用文本生成模型", a["what"])
        self.assertNotIn("工地", a["risk"])
        self.assertIn("热度较高", a["assessment"])
        self.assertTrue(a["evidence_thin"])

    def test_fully_scenario_text_gets_fallback(self):
        analyzed = [{
            "title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/SulphurAI/Sulphur-3",
            "what": "上传一张施工现场照片，它能描述隐患。",
        }]
        summarize.apply_thin_evidence(analyzed, self.thin_urls, self.thin_titles)
        self.assertIn("任务: text-to-video", analyzed[0]["what"])
        self.assertIn("无法确认具体能力", analyzed[0]["what"])

    def test_sufficient_item_untouched(self):
        original = {
            "title": "obra/superpowers", "url": "https://github.com/obra/superpowers",
            "what": "一个面向 AI 编程助手的技能框架。",
            "industry_use": "关联较弱，暂不影响交通行业。",
            "capability": "帮开发者组织复杂任务。",
            "assessment": "社区活跃。", "risk": "生态尚早。",
        }
        analyzed = [dict(original)]
        n = summarize.apply_thin_evidence(analyzed, self.thin_urls, self.thin_titles)
        self.assertEqual(n, 0)
        self.assertEqual(analyzed[0], original)          # 一个字段都没变
        self.assertNotIn("evidence_thin", analyzed[0])   # 也没有多出标记字段


class TestMergeOrder(unittest.TestCase):
    def test_restores_input_order(self):
        items = [{"title": "a", "url": "u1"}, {"title": "b", "url": "u2"},
                 {"title": "c", "url": "u3"}]
        results = [{"title": "c", "url": "u3"}, {"title": "a", "url": "u1"},
                   {"title": "b", "url": "u2"}]
        got = summarize._merge_in_input_order(items, results)
        self.assertEqual([r["title"] for r in got], ["a", "b", "c"])

    def test_keeps_unmatched(self):
        items = [{"title": "a", "url": "u1"}]
        results = [{"title": "a", "url": "u1"}, {"title": "zzz", "url": "u9"}]
        got = summarize._merge_in_input_order(items, results)
        self.assertEqual(len(got), 2)


class TestEndToEndMain(unittest.TestCase):
    """端到端：伪造 LLM 返回，跑完整 main()，检查落盘结果。

    伪造的模型输出故意「编场景」——看约束是否在最后一公里真的拦下。
    """

    def _fake_post(self, api_url, api_key, payload, label="api"):
        msgs = payload["messages"]
        system = msgs[0]["content"] if msgs[0].get("role") == "system" else ""
        if system.startswith(summarize.THIN_SUMMARY_PROMPT):
            # 模型不听话，照样写了行业价值和场景
            return [{"title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/a/s3",
                     "source": "HuggingFace 热门模型", "brief": "一个文本生成模型",
                     "what": "这是一个通用文本生成模型。比如上传一张施工现场照片就能描述隐患。",
                     "industry_use": "可用于施工成本管控",
                     "capability": "上传图纸后自动解析",
                     "assessment": "属于基础模型。", "risk": "适合用在工地巡检场景。"}]
        if system.startswith(summarize.QWEN_SUMMARY_PROMPT):
            return [{"title": "obra/superpowers", "url": "https://github.com/o/s",
                     "source": "GitHub 趋势榜", "brief": "AI 编程技能框架",
                     "what": "一个面向 AI 编程助手的技能框架。",
                     "industry_use": "与交通行业无直接关联。",
                     "capability": "帮开发者组织复杂任务。",
                     "assessment": "社区活跃。", "risk": "生态尚早。"}]
        if system.startswith(summarize.KIMI_SCORE_PROMPT):
            return [{"title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/a/s3",
                     "importance": 2, "maturity": "B"},
                    {"title": "obra/superpowers", "url": "https://github.com/o/s",
                     "importance": 3, "maturity": "A"}]
        return {"overview": "总览", "conclusions": ["结论"], "top_picks": [],
                "industry_use": "整体启示", "risks": "风险"}

    def test_main_writes_constrained_report(self):
        import tempfile
        tmp = tempfile.mkdtemp()
        raw_path = os.path.join(tmp, "raw.json")
        out_dir = os.path.join(tmp, "reports")
        raw = {
            "fetched_at": "2026-11-30 08:00 (北京时间)",
            "items": [
                {"title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/a/s3",
                 "source": "HuggingFace 热门模型", "description": "任务: text-to-video",
                 "extra": "❤ 10"},
                {"title": "obra/superpowers", "url": "https://github.com/o/s",
                 "source": "GitHub 趋势榜",
                 "description": "An agentic skills framework & software development methodology.",
                 "extra": "Shell | 1k"},
            ],
        }
        with open(raw_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)

        orig = (summarize.RAW, summarize.OUT_DIR, summarize._post_json,
                summarize.QWEN_API_KEY, summarize.KIMI_API_KEY)
        summarize.RAW, summarize.OUT_DIR = raw_path, out_dir
        summarize._post_json = self._fake_post
        summarize.QWEN_API_KEY, summarize.KIMI_API_KEY = "test-key", "test-key"
        try:
            summarize.main()
        finally:
            (summarize.RAW, summarize.OUT_DIR, summarize._post_json,
             summarize.QWEN_API_KEY, summarize.KIMI_API_KEY) = orig

        with open(os.path.join(out_dir, "2026-11-30.json"), encoding="utf-8") as f:
            report = json.load(f)
        thin, suf = report["items"][0], report["items"][1]

        # 顺序还原成输入顺序（分批/分组调用会打乱）
        self.assertEqual([i["title"] for i in report["items"]],
                         ["SulphurAI/Sulphur-3", "obra/superpowers"])
        # 薄依据：标记 + 空行业价值 + 空能力 + 场景句被删
        self.assertTrue(thin["evidence_thin"])
        self.assertIs(thin["grounded"], False)
        self.assertEqual(thin["industry_use"], "")
        self.assertEqual(thin["capability"], "")
        self.assertNotIn("比如", thin["what"])
        self.assertNotIn("施工现场", thin["what"])
        self.assertNotIn("工地", thin["risk"])
        # 充分依据：一个字段都没被改，也没多出标记
        self.assertNotIn("evidence_thin", suf)
        self.assertIs(suf["grounded"], True)
        self.assertEqual(suf["industry_use"], "与交通行业无直接关联。")
        self.assertEqual(suf["capability"], "帮开发者组织复杂任务。")
        self.assertEqual(suf["what"], "一个面向 AI 编程助手的技能框架。")
        self.assertEqual(suf["assessment"], "社区活跃。")


if __name__ == "__main__":
    unittest.main(verbosity=2)
