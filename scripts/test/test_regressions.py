#!/usr/bin/env python3
"""两条固定回归用例：以后任何人改 prompt / 改渲染，这两条必须继续被拦住。

1. Sulphur-3 —— 依据是 text-to-video，解读写成「通用文本模型」
2. Gemini Neon —— 依据只有标题，解读断言「官方未发布」
"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize as S  # noqa: E402


def _fake_llm(per_item):
    """伪造 LLM：按 system prompt 分派，返回预先写好的错误输出"""
    def _post(api_url, api_key, payload, label="api"):
        msgs = payload["messages"]
        system = msgs[0]["content"] if msgs[0].get("role") == "system" else ""
        # 系统提示词现在会追加【当前时间】块，用 startswith 匹配
        if system.startswith(S.THIN_SUMMARY_PROMPT):
            return [per_item["thin"]]
        if system.startswith(S.QWEN_SUMMARY_PROMPT):
            return [per_item["full"]]
        if system.startswith(S.KIMI_SCORE_PROMPT):
            user = msgs[-1]["content"]
            out = []
            for key in ("full", "thin"):
                d = per_item.get(key) or {}
                if d.get("title") and d["title"] in user:
                    out.append({"title": d["title"], "url": d.get("url", ""),
                                "importance": 3, "maturity": "B"})
            return out
        return {"overview": "x", "conclusions": ["y"], "top_picks": [],
                "industry_use": "z", "risks": "w"}
    return _post


class RegressionBase(unittest.TestCase):
    def run_pipeline(self, raw_items, outputs, verify=None):
        import json
        import tempfile
        tmp = tempfile.mkdtemp()
        raw_path = os.path.join(tmp, "raw.json")
        out_dir = os.path.join(tmp, "reports")
        with open(raw_path, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": "2026-11-30 08:00 (北京时间)",
                       "items": raw_items}, f, ensure_ascii=False)

        orig = (S.RAW, S.OUT_DIR, S._post_json, S.QWEN_API_KEY, S.KIMI_API_KEY,
                S.verify_item)
        S.RAW, S.OUT_DIR = raw_path, out_dir
        S._post_json = _fake_llm(outputs)
        S.QWEN_API_KEY = S.KIMI_API_KEY = "test-key"
        S.verify_item = verify or (lambda i, deadline=None: {
            "status": "none", "evidence": "", "source": "", "checked": 1})
        try:
            S.main()
        finally:
            (S.RAW, S.OUT_DIR, S._post_json, S.QWEN_API_KEY, S.KIMI_API_KEY,
             S.verify_item) = orig
        with open(os.path.join(out_dir, "2026-11-30.json"), encoding="utf-8") as f:
            return json.load(f)


class TestSulphur3(RegressionBase):
    """视频模型被写成文本模型 —— 依据与结论的领域不能对不上"""

    def test_modality_conflict_is_flagged(self):
        raw = [{"title": "SulphurAI/Sulphur-3", "url": "https://huggingface.co/SulphurAI/Sulphur-3",
                "source": "HuggingFace 热门模型", "description": "任务: text-to-video",
                "extra": "❤ 10"}]
        out = {"thin": {"title": "SulphurAI/Sulphur-3",
                        "url": "https://huggingface.co/SulphurAI/Sulphur-3",
                        "source": "HuggingFace 热门模型", "brief": "一个文本模型",
                        "what": "这是通用文本生成模型，类似简化版 ChatGPT。",
                        "industry_use": "可用于生成报告", "capability": "写文章",
                        "assessment": "属于基础文本模型。", "risk": "需定制"},
               "full": {}}
        report = self.run_pipeline(raw, out)
        item = report["items"][0]
        # 1) 冲突被识别
        self.assertEqual(item.get("claim_conflict"),
                         {"evidence": ["video"], "generated": ["text"]})
        # 2) 置信度被压到低
        self.assertEqual(item["confidence"], "low")
        # 3) 卡片上必须看得见
        self.assertIn("与来源不一致", item["assessment"])
        # 4) 薄依据下行业价值/能力被清空
        self.assertEqual(item["industry_use"], "")

    def test_no_false_conflict_on_consistent_item(self):
        raw = [{"title": "acme/tts-2", "url": "https://huggingface.co/acme/tts-2",
                "source": "HuggingFace 热门模型", "description": "任务: text-to-speech",
                "extra": "❤ 5"}]
        out = {"thin": {"title": "acme/tts-2", "url": "https://huggingface.co/acme/tts-2",
                        "source": "HuggingFace 热门模型", "brief": "语音合成模型",
                        "what": "把文字转成语音。", "industry_use": "", "capability": "",
                        "assessment": "属于语音类模型。", "risk": "需试听"},
               "full": {}}
        item = self.run_pipeline(raw, out)["items"][0]
        self.assertIsNone(item.get("claim_conflict"))


class TestGeminiNeon(RegressionBase):
    """「官方未发布 Neon」—— 没核验到就不许留下这个结论"""

    def _run(self, verify):
        raw = [{"title": "谷歌Tibo亲授Gemini 4 Neon内部打开方式",
                "url": "https://www.qbitai.com/neon.html", "source": "量子位",
                "description": "量子位报道谷歌内部演示 Gemini 4 Neon 的交互方式。",
                "extra": ""}]
        out = {"thin": {},
               "full": {"title": "谷歌Tibo亲授Gemini 4 Neon内部打开方式",
                        "url": "https://www.qbitai.com/neon.html", "source": "量子位",
                        "brief": "谷歌演示新模型", "what": "介绍一个新模式。",
                        "industry_use": "关联较弱", "capability": "观察交互变化",
                        "assessment": ("标题夸张，疑似营销炒作；Gemini官方未发布‘Neon’版本，"
                                       "时间戳（2026年）异常，可信度低。"),
                        "risk": "需核对官方说法"}}
        return self.run_pipeline(raw, out, verify=verify)["items"][0]

    def test_unverified_denial_never_ships(self):
        item = self._run(None)      # 核验不到
        text = " ".join(str(item.get(k) or "")
                        for k in ("brief", "what", "capability", "assessment", "risk"))
        self.assertNotIn("官方未发布", text)          # 断言被删
        self.assertNotIn("时间戳", text)              # 时间判断被删
        self.assertIn("未能核实", item["assessment"])  # 但不沉默
        self.assertEqual(item["confidence"], "low")

    def test_verified_denial_rewritten_with_evidence(self):
        def verify(i, deadline=None):
            return {"status": "found", "evidence": "gemini 4 neon",
                    "strength": "page_text", "origin": "probe",
                    "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
        item = self._run(verify)
        self.assertNotIn("官方未发布", item["assessment"])
        self.assertIn("正文中读到", item["assessment"])
        self.assertIn("deepmind.google", item["assessment"])
        # 拼出来的地址必须交代来源，且不许写进 verify_source 冒充找到的证据
        self.assertIn("模板推导", item["assessment"])
        self.assertIsNone(item.get("verify_source"))
        self.assertEqual(item["confidence"], "medium")


class TestInvariant(unittest.TestCase):
    """不变式：跑完流水线后，不可能还留着没有证据的断言"""

    def test_unsupported_assertions_detects_history(self):
        hist = {"assessment": "Gemini官方未发布‘Neon’版本，时间戳（2026年）异常。"}
        self.assertTrue(S.unsupported_assertions(hist))

    def test_source_attributed_claims_are_not_assertions(self):
        rep = {"assessment": "文章称该模型尚未发布，需等官方公告。"}
        self.assertEqual(S.unsupported_assertions(rep), [])

    def test_verified_item_has_no_unsupported(self):
        ok = {"assessment": "核验：官方已发布。", "verify_status": "found",
              "claim_unverified": []}
        self.assertEqual(S.unsupported_assertions(ok), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
