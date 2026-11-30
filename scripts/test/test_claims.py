#!/usr/bin/env python3
"""否定性断言治理的单元测试（不联网）。

覆盖三件事：
  1. 时间类判断（基于训练截止）无条件删除，且不留「没有理由的结论」
  2. 存在性否定先核验；核验不到只能写「未能核实」，不能下否定结论
  3. 置信度分层
"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize as S  # noqa: E402


def item(**kw):
    base = {"title": "谷歌Tibo亲授Gemini 4 Neon内部打开方式",
            "url": "https://www.qbitai.com/1.html", "source": "量子位",
            "brief": "b", "what": "w", "capability": "c", "risk": "r",
            "assessment": "a"}
    base.update(kw)
    return base


class TestTimeClaims(unittest.TestCase):
    def test_user_reported_case(self):
        t = ("标题夸张，内容缺乏实证，疑似营销炒作；"
             "Gemini官方未发布‘Neon’版本，时间戳（2026年）异常，可信度低。")
        out = S._strip_time_claims(t)
        self.assertNotIn("时间戳", out)
        self.assertNotIn("2026", out)

    def test_bracket_form_keeps_rest(self):
        t = "纯开发者工具，热度低（发布时间为未来日期，疑似测试或占位），无行业适配痕迹。"
        self.assertEqual(S._strip_time_claims(t),
                         "纯开发者工具，热度低，无行业适配痕迹。")

    def test_verdict_without_reason_dropped(self):
        # 删理由留结论 = 更危险（「应完全忽略」变成没有依据的指令）
        t = "时间戳异常（2026 年），项目可信度低；业务单位应完全忽略此类信息。"
        self.assertEqual(S._strip_time_claims(t), "")

    def test_fabricated_time_claim(self):
        t = "新建于 2026 年（明显虚构时间），属娱乐向极客项目；热度虚高，真实性存疑。"
        out = S._strip_time_claims(t)
        self.assertNotIn("虚构", out)
        self.assertIn("新建于 2026 年", out)   # 事实保留

    def test_clean_text_untouched(self):
        t = "开源项目，星标增长快，适合小团队试用。"
        self.assertEqual(S._strip_time_claims(t), t)


class TestDenialClaims(unittest.TestCase):
    def test_denial_sentence_removed(self):
        t = "Gemini官方未发布‘Neon’版本。其余内容属实。"
        out, removed = S._strip_denial_sentences(t)
        self.assertTrue(removed)
        self.assertNotIn("未发布", out)
        self.assertIn("其余内容属实", out)

    def test_clean_text_not_flagged(self):
        out, removed = S._strip_denial_sentences("这是一篇介绍新模型的文章。")
        self.assertFalse(removed)


class TestConfidence(unittest.TestCase):
    def setUp(self):
        self._orig = S.verify_item
        S.verify_item = lambda i, deadline=None: {"status": "none", "evidence": "",
                                                  "source": ""}

    def tearDown(self):
        S.verify_item = self._orig

    def test_clean_item_is_high_and_untouched(self):
        it = item(assessment="开源项目，社区活跃。")
        before = dict(it)
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "high")
        self.assertEqual(it["assessment"], before["assessment"])

    def test_time_claim_becomes_medium(self):
        it = item(assessment="时间戳异常（2026 年），可信度低。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "medium")
        self.assertNotIn("时间戳", it["assessment"])
        self.assertTrue(it["assessment"].strip())        # 不许留空（不沉默）

    def test_unverified_denial_is_low_with_note(self):
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "low")
        self.assertIn("未能核实", it["assessment"])
        self.assertIn("超出模型知识范围", it["assessment"])

    def test_thin_item_is_low(self):
        it = item(evidence_thin=True, assessment="普通描述。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "low")


class TestVerifiedPath(unittest.TestCase):
    def setUp(self):
        self._orig = S.verify_item

    def tearDown(self):
        S.verify_item = self._orig

    def test_verified_denial_becomes_medium(self):
        S.verify_item = lambda i, deadline=None: {
            "status": "found", "evidence": "gemini 4 neon",
            "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "medium")
        self.assertIn("官方已发布", it["assessment"])
        self.assertIn("deepmind.google", it["assessment"])
        self.assertNotIn("官方未发布", it["assessment"])

    def test_verifier_crash_degrades_safely(self):
        def boom(i, deadline=None):
            raise RuntimeError("network down")
        S.verify_item = boom
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])          # 不许抛出去
        self.assertEqual(it["confidence"], "low")
        self.assertIn("未能核实", it["assessment"])

    def test_not_found_never_says_not_released(self):
        S.verify_item = lambda i, deadline=None: {
            "status": "none", "evidence": "", "source": "", "checked": 3}
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])
        text = it["assessment"]
        self.assertIn("未找到相关页面", text)
        self.assertIn("不能据此认定未发布", text)
        self.assertNotIn("官方未发布", text)
        self.assertEqual(it["confidence"], "low")


class TestOfficialMap(unittest.TestCase):
    """厂商 → 官方来源：映射表驱动，不走开放式搜索"""

    def test_map_loads(self):
        m = S._official_map()
        self.assertGreaterEqual(len(m), 8)
        self.assertIn("google", m)
        self.assertTrue(any("{slug}" in s["url"]
                            for s in m["google"]["sources"]))

    def test_detect_vendor(self):
        self.assertEqual(S._detect_vendor({"title": "谷歌 Gemini 4 Neon"})[0], "google")
        self.assertEqual(S._detect_vendor({"title": "Claude Opus 5.5"})[0], "anthropic")
        self.assertIsNone(S._detect_vendor({"title": "某小厂发布 FooBar"})[0])

    def test_entity_phrases_are_contiguous(self):
        p = S._entity_phrases("谷歌Tibo亲授Gemini 4 Neon内部打开方式")
        self.assertIn("gemini 4 neon", p)
        self.assertNotIn("tibo neon", p)      # 不相邻的两个词不能拼在一起

    def test_phrase_match_requires_contiguity(self):
        # 索引页里 Gemini 和 Quantum 各自出现，不能算找到「Gemini 9 Quantum」
        page = "<html>Gemini models. Quantum computing at Google.</html>"
        self.assertEqual(S._page_match(page, ["gemini 9 quantum"]), "")
        page2 = "<html>Gemini 4 Neon - Model Card</html>"
        self.assertEqual(S._page_match(page2, ["gemini 4 neon"]), "gemini 4 neon")

    def test_slug_match(self):
        page = '<a href="/models/model-cards/gemini-4-neon/">x</a>'
        self.assertEqual(S._page_match(page, [], ["gemini-4-neon"]), "gemini-4-neon")

    def test_unmapped_vendor(self):
        r = S.verify_item({"title": "某小厂发布 FooBar 9000 超导芯片"})
        self.assertEqual(r["status"], "unmapped")

    def test_fetch_failure_gives_none(self):
        orig = S._fetch_raw
        S._fetch_raw = lambda url, timeout=8: (0, "")
        try:
            r = S.verify_item({"title": "Gemini 4 Neon"}, deadline=0)
            self.assertEqual(r["status"], "none")
        finally:
            S._fetch_raw = orig


if __name__ == "__main__":
    unittest.main(verbosity=2)
