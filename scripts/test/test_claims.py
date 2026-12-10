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
        """核到证据就改写；但「只在页面源里命中」时不许说成「已发布」"""
        S.verify_item = lambda i, deadline=None: {
            "status": "found", "evidence": "gemini 4 neon", "strength": "page_html",
            "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
        it = item(assessment="Gemini官方未发布‘Neon’版本。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "medium")
        self.assertIn("deepmind.google", it["assessment"])
        self.assertIn("未读到正文", it["assessment"])
        self.assertNotIn("官方未发布", it["assessment"])
        self.assertNotIn("官方已发布", it["assessment"])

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


class TestEvidenceStrength(unittest.TestCase):
    """证据强度必须分级：读到正文 / 只在 HTML 里命中 / 没找到"""

    PAGE_HTML_ONLY = ("<html><head><title>Gemini 4 Neon - Model Card</title></head>"
                      "<body><div>Gemini 4 Neon</div>"
                      "<script>window.x='Gemini 4 Neon'</script></body></html>")
    PAGE_WITH_TEXT = ("<html><head><title>Doc</title></head><body>"
                      "<p>Gemini 4 Neon is a video generation model released by "
                      "Google DeepMind and available for early access.</p>"
                      "</body></html>")

    def _run(self, html):
        orig = S._fetch_raw
        S._fetch_raw = lambda url, timeout=8: (200, html)
        try:
            return S.verify_item({"title": "Gemini 4 Neon"}, deadline=None)
        finally:
            S._fetch_raw = orig

    def test_html_only_is_weaker(self):
        r = self._run(self.PAGE_HTML_ONLY)
        self.assertEqual(r["status"], "found")
        self.assertEqual(r["strength"], "page_html")

    def test_readable_text_is_stronger(self):
        r = self._run(self.PAGE_WITH_TEXT)
        self.assertEqual(r["status"], "found")
        self.assertEqual(r["strength"], "page_text")

    def test_wording_differs_by_strength(self):
        orig = S.verify_item
        for strength, expect, forbid in (
                ("page_html", "未读到正文", "正文中读到"),
                ("page_text", "正文中读到", "未读到正文")):
            S.verify_item = lambda i, deadline=None, st=strength: {
                "status": "found", "evidence": "gemini 4 neon", "strength": st,
                "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
            try:
                it = item(assessment="Gemini官方未发布‘Neon’版本。")
                S.apply_claim_guards([it])
                self.assertIn(expect, it["assessment"])
                self.assertNotIn(forbid, it["assessment"])
            finally:
                S.verify_item = orig

    def test_verify_disabled_never_says_verified(self):
        orig_verify, orig_flag = S.verify_item, S.VERIFY_ENABLED
        S.VERIFY_ENABLED = False
        S.verify_item = lambda i, deadline=None: {"status": "found",
                                                  "evidence": "x", "source": "https://a.b"}
        try:
            it = item(assessment="Gemini官方未发布‘Neon’版本。")
            S.apply_claim_guards([it])
            self.assertNotIn("已核验", it["assessment"])
            self.assertIn("联网核验已关闭", it["assessment"])
            self.assertEqual(it["confidence"], "low")
        finally:
            S.verify_item, S.VERIFY_ENABLED = orig_verify, orig_flag


class TestSourceProvenance(unittest.TestCase):
    """拼出来的地址绝不能冒充「找到的证据」"""

    def _run(self, origin):
        orig = S.verify_item
        S.verify_item = lambda i, deadline=None, o=origin: {
            "status": "found", "evidence": "gemini 4 neon", "strength": "page_text",
            "origin": o,
            "source": "https://deepmind.google/models/model-cards/gemini-4-neon/"}
        try:
            it = item(assessment="Gemini官方未发布‘Neon’版本。")
            S.apply_claim_guards([it])
            return it
        finally:
            S.verify_item = orig

    def test_probe_url_is_not_reported_as_source(self):
        it = self._run("probe")
        self.assertIsNone(it.get("verify_source"))          # 不许冒充
        self.assertIn("verify_probe_url", it)               # 但要留痕
        self.assertIn("模板推导", it["assessment"])          # 且对读者交代

    def test_map_url_is_reported_as_source(self):
        it = self._run("map")
        self.assertEqual(it.get("verify_source"),
                         "https://deepmind.google/models/model-cards/gemini-4-neon/")
        self.assertNotIn("verify_probe_url", it)

    def test_verify_item_marks_origin(self):
        html = ("<html><body><p>Gemini 4 Neon is a model released by Google "
                "DeepMind for complex coding and reasoning tasks.</p></body></html>")
        orig = S._fetch_raw
        S._fetch_raw = lambda url, timeout=8: (200, html)
        try:
            r = S.verify_item({"title": "Gemini 4 Neon"}, deadline=None)
            self.assertIn(r["origin"], ("map", "probe"))
            self.assertEqual(r["strength"], "page_text")
        finally:
            S._fetch_raw = orig


class TestDateContext(unittest.TestCase):
    """模型没有内置时钟：单条解读/评分必须注入当前日期，否则它拿训练截止当现在"""

    def test_date_block_content(self):
        blk = S.date_context("2026-11-30")
        self.assertIn("2026-11-30", blk)
        self.assertIn("不会晚于", blk)
        self.assertIn("不要根据自身训练知识判断", blk)

    def _captured(self, fn, **kw):
        got = {}
        orig = (S._post_json, S.DEEPSEEK_API_KEY, S.LLM_PROVIDER)
        S._post_json = lambda u, k, payload, label="api": got.setdefault("p", payload)
        S.DEEPSEEK_API_KEY, S.LLM_PROVIDER = "test", "deepseek"
        try:
            fn([{"title": "t", "url": "u"}], **kw)
        finally:
            S._post_json, S.DEEPSEEK_API_KEY, S.LLM_PROVIDER = orig
        return got["p"]["messages"][0]["content"]

    def test_every_call_injects_date(self):
        for fn in (S.call_qwen_summary, S.call_qwen_summary_thin,
                   S.call_scorer_score, S._call_scorer_full):
            sysmsg = self._captured(fn, date_str="2026-11-30")
            self.assertIn("当前日期：2026-11-30", sysmsg, fn.__name__)

    def test_base_prompt_unchanged(self):
        # 只追加，不改主体：便于和历史提示词比对
        sysmsg = self._captured(S.call_qwen_summary, date_str="2026-11-30")
        self.assertTrue(sysmsg.startswith(S.QWEN_SUMMARY_PROMPT))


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
