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
            "status": "official", "evidence": "Gemini Neon",
            "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "medium")
        self.assertIn("已", it["assessment"])
        self.assertIn("撤回", it["assessment"])
        # 提示语里会复述「原未发布判断已撤回」，这是有意为之
        self.assertIn("撤回", it["assessment"])

    def test_verifier_crash_degrades_safely(self):
        def boom(i, deadline=None):
            raise RuntimeError("network down")
        S.verify_item = boom
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])          # 不许抛出去
        self.assertEqual(it["confidence"], "low")
        self.assertIn("未能核实", it["assessment"])


class TestVerificationRules(unittest.TestCase):
    def test_no_pure_number_tokens(self):
        self.assertNotIn("4", S._tokens("Gemini 4 Neon"))
        self.assertIn("Neon", S._tokens("Gemini 4 Neon"))

    def test_requires_two_token_hit(self):
        # 单词命中太容易误报（tibo.cc、foobar2000.org 都是这么撞上的）
        self.assertLess(len(S._page_hits(["Tibo"], "TIBO · Codex 重置动态")), 2)
        self.assertEqual(len(S._page_hits(["Gemini", "Neon"],
                                          "Gemini 4 Neon - Model Card")), 2)

    def test_query_variants_skip_leading_person_name(self):
        qs = S._queries("谷歌Tibo亲授Gemini 4 Neon内部打开方式")
        self.assertTrue(any("Gemini" in q and "Tibo" not in q for q in qs))

    def test_network_failure_returns_none(self):
        orig = S._fetch_verify_page
        S._fetch_verify_page = lambda u, timeout=8: ""
        try:
            r = S.verify_item({"title": "Foo Bar Baz"}, deadline=0)
            self.assertEqual(r["status"], "none")
        finally:
            S._fetch_verify_page = orig


if __name__ == "__main__":
    unittest.main(verbosity=2)
