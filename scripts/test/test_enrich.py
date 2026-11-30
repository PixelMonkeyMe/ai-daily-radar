#!/usr/bin/env python3
"""RSS 正文补抓（enrich_thin_descriptions）的降级与边界测试。

重点不是「能不能抓到」，而是**抓不到时日报照常出**：
403 / 超时 / 解析不出 / 超预算 / 开关关闭，都必须安静地保留原摘要。
"""
import os
import sys
import time
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import fetch_sources as F  # noqa: E402

GOOD = "货运自动驾驶正在由细分赛道变成兵家必争。原本深耕乘用车的团队开始切入商用车赛道，发布会一场接一场。" * 6


def _items():
    return [
        {"source": "量子位", "title": "薄摘要", "url": "https://www.qbitai.com/1.html",
         "description": "沙利文报告"},
        {"source": "量子位", "title": "空摘要", "url": "https://www.qbitai.com/2.html",
         "description": ""},
        {"source": "量子位", "title": "本来就充分", "url": "https://www.qbitai.com/3.html",
         "description": "这是一段足够长的真实摘要，讲清楚了模型能力与适用边界，不需要补抓。"},
        {"source": "Hacker News", "title": "HN 外链", "url": "https://example.com/post",
         "description": "212 points | 98 评论"},
        {"source": "Hacker News", "title": "HN 无外链", "url": "https://news.ycombinator.com/item?id=1",
         "description": "100 points | 10 评论"},
        {"source": "Product Hunt", "title": "不在覆盖范围", "url": "https://www.producthunt.com/x",
         "description": "点"},
    ]


class TestEnrichDegradation(unittest.TestCase):
    def setUp(self):
        self.orig = (F.article_text, F.article_excerpt)
        self.calls = []

    def tearDown(self):
        F.article_text, F.article_excerpt = self.orig

    def _patch(self, fn):
        def wrapper(url, max_chars=500, timeout=8):
            self.calls.append(url)
            return fn(url, max_chars, timeout)

        def wrapper_ex(url, title="", max_chars=900, timeout=8):
            self.calls.append(url)
            return fn(url, max_chars, timeout)
        F.article_text = wrapper
        F.article_excerpt = wrapper_ex

    def test_success_fills_and_truncates(self):
        self._patch(lambda u, m, t: GOOD)
        items = _items()
        n = F.enrich_thin_descriptions(items)
        # 量子位 2 条 + HN 外链 1 条 = 3（充分的那条、HN 无外链、PH 都不碰）
        self.assertEqual(n, 3)
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(any("producthunt" in u for u in self.calls))
        self.assertFalse(any("item?id" in u for u in self.calls))
        for it in items[:2]:
            self.assertLessEqual(len(it["description"]), F.DESC_MAX)

    def test_exception_keeps_original(self):
        def boom(url, m, t):
            raise RuntimeError("403 Forbidden")
        self._patch(boom)
        items = _items()
        before = [dict(i) for i in items]
        n = F.enrich_thin_descriptions(items)   # 不抛异常
        self.assertEqual(n, 0)
        self.assertEqual([i["description"] for i in items],
                         [i["description"] for i in before])

    def test_empty_result_keeps_original(self):
        self._patch(lambda u, m, t: "")          # 超时/403/解析不出统一退化成空串
        items = _items()
        n = F.enrich_thin_descriptions(items)
        self.assertEqual(n, 0)
        self.assertEqual(items[0]["description"], "沙利文报告")
        self.assertEqual(items[1]["description"], "")

    def test_too_short_result_rejected(self):
        self._patch(lambda u, m, t: "太短")       # 补了也还是薄，不算成功
        items = _items()
        self.assertEqual(F.enrich_thin_descriptions(items), 0)
        self.assertEqual(items[0]["description"], "沙利文报告")

    def test_budget_caps_wall_time(self):
        def slow(url, m, t):
            time.sleep(2)
            return GOOD
        self._patch(slow)
        items = _items()
        t0 = time.monotonic()
        n = F.enrich_thin_descriptions(items, budget=0.3)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5, "超预算后必须立刻返回，不能等慢请求")
        self.assertEqual(n, 0)

    def test_switch_off(self):
        self._patch(lambda u, m, t: GOOD)
        orig = F.ENRICH_ENABLED
        F.ENRICH_ENABLED = False
        try:
            self.assertEqual(F.enrich_thin_descriptions(_items()), 0)
            self.assertEqual(self.calls, [])
        finally:
            F.ENRICH_ENABLED = orig


class TestArticleTextShared(unittest.TestCase):
    """抓取层与审计层共用同一份解析，避免规则漂移"""

    def test_signature(self):
        from fetch_grounding import article_text
        self.assertTrue(callable(article_text))

    def test_unreachable_returns_empty(self):
        from fetch_grounding import article_text
        # 不存在的域名：必须返回空串而不是抛异常
        self.assertEqual(article_text("https://no-such-host.invalid/x", timeout=2), "")


class TestBoilerplateGuard(unittest.TestCase):
    """站点固定文案不能当依据（arXivLabs / cookie / 订阅提示）"""

    def test_boilerplate_paragraph_skipped(self):
        from bs4 import BeautifulSoup
        from fetch_grounding import _paragraphs
        html = ("<html><body><div class='content'>"
                "<p>arXivLabs is a framework that allows collaborators to develop "
                "and share new arXiv features directly on our website.</p>"
                "<p>We study the asymptotics of Toeplitz plus Hankel determinants "
                "with non-identical symbols and give a full uniform expansion valid "
                "in the whole regime, which settles the open question left in the "
                "previous literature on this model.</p>"
                "</div></body></html>")
        paras = _paragraphs(BeautifulSoup(html, "html.parser"))
        self.assertEqual(len(paras), 1)
        self.assertIn("asymptotics", paras[0])


GOOD_CARD = """---
license: apache-2.0
base_model: Qwen/Qwen3-8B
tags:
- text-generation
---
# Inkling-2-Mini

[![Model](https://img.shields.io/badge/Model-blue)](https://x)
![badge](https://img.shields.io/badge/x-y)

## Model Description

Inkling-2-Mini is a 3B parameter multimodal model that reads screenshots and
answers questions about interface layout. It runs on a single consumer GPU.

## License
Licensed under the Apache License, Version 2.0.

## Citation
@article{inkling2026, title={Inkling}}
"""

BADGE_ONLY_CARD = """---
license: mit
---
# Foo

[![Downloads](https://img.shields.io/badge/d-y)](https://x)
![img](https://y)
"""

TEMPLATE_ONLY_CARD = """---
license: llama3
---
This model card was generated automatically.
Licensed under the Llama 3 Community License.
Please cite this model if you use it.
"""


class TestHuggingFaceCard(unittest.TestCase):
    """模型卡大量是伪内容：宁可判不出来，也不能把模板语当依据"""

    def test_real_description_kept(self):
        out = F.hf_card_clean(GOOD_CARD)
        self.assertIn("multimodal model", out)
        self.assertIn("consumer GPU", out)
        self.assertNotIn("license", out.lower())
        self.assertNotIn("---", out)
        self.assertNotIn("img.shields.io", out)
        self.assertNotIn("http", out)
        self.assertNotIn("@article", out)

    def test_badge_and_license_only_yields_nothing(self):
        self.assertEqual(F.hf_card_clean(BADGE_ONLY_CARD), "")

    def test_template_only_yields_nothing(self):
        self.assertEqual(F.hf_card_clean(TEMPLATE_ONLY_CARD), "")

    def test_empty_card_yields_nothing(self):
        self.assertEqual(F.hf_card_clean("---\nlicense: other\n---\n"), "")
        self.assertEqual(F.hf_card_clean(""), "")

    def test_url_only_card_yields_nothing(self):
        # 实测踩到的坑：LTX 的卡只有一个 playground 链接，被算成 43 字「有依据」
        card = (
            '---' + chr(10) + 'license: other' + chr(10) + '---' + chr(10)
            + 'https://app.ltx.studio/ltx-2-playground/i2v' + chr(10)
        )
        self.assertEqual(F.hf_card_clean(card), '')

    def test_link_bar_line_dropped(self):
        card = (
            '---' + chr(10) + 'license: apache-2.0' + chr(10) + '---' + chr(10)
            + '[Playground](https://a) | [Tinker Cookbook](https://b)' + chr(10) + chr(10)
            + 'Inkling 2 Mini is a general purpose multimodal model that accepts '
            + 'text and image inputs and generates text outputs, designed for '
            + 'efficient on-device inference in production.' + chr(10)
        )
        out = F.hf_card_clean(card)
        self.assertNotIn('Playground', out)
        self.assertNotIn('Tinker', out)
        self.assertIn('multimodal model', out)

    def test_entities_and_emphasis_stripped(self):
        card = (
            '---' + chr(10) + 'license: mit' + chr(10) + '---' + chr(10)
            + 'A &amp; B &nbsp;|&nbsp; Demo &nbsp;|&nbsp; Discord' + chr(10) + chr(10)
            + '**Bold** text with code and a link https://x.y/z inside a '
            + 'sentence that is long enough to survive the length check.' + chr(10)
        )
        out = F.hf_card_clean(card)
        self.assertNotIn('&nbsp;', out)
        self.assertNotIn('**', out)
        self.assertNotIn('https://', out)
        self.assertIn('Bold text', out)


    def test_nav_bar_stuck_to_text_dropped(self):
        card = (
            '---' + chr(10) + 'license: apache-2.0' + chr(10) + '---' + chr(10)
            + '[Playground](https://a) | [Tinker Cookbook](https://b) '
            + 'Inkling 2 Mini is a general purpose multimodal model that accepts '
            + 'text and image inputs and generates text outputs for teams.'
            + chr(10)
        )
        out = F.hf_card_clean(card)
        self.assertNotIn('Playground', out)
        self.assertNotIn('Tinker', out)
        self.assertTrue(out.startswith('Inkling 2 Mini is'))

    def test_carddata_url_only_rejected(self):
        import requests

        class R:
            status_code = 404
            text = ''

            def json(self):
                return {'cardData': {'demo': 'https://app.example.com/playground/run'}}
        orig = requests.get
        requests.get = lambda *a, **kw: R()
        try:
            self.assertEqual(F.hf_card_text('https://huggingface.co/o/m', timeout=1), '')
        finally:
            requests.get = orig

    def test_gated_model_legal_notice_rejected(self):
        card = (
            '---' + chr(10) + 'license: other' + chr(10) + '---' + chr(10)
            + 'When you click “Agree and Access”, Hugging Face will share with '
            + 'us your contact details. In accordance with our Privacy Policy we may '
            + 'process and use your data.' + chr(10)
        )
        self.assertEqual(F.hf_card_clean(card), '')

    def test_nav_vocabulary_prefix_stripped(self):
        card = (
            '---' + chr(10) + 'license: mit' + chr(10) + '---' + chr(10)
            + 'Discord A 27B ternary model built for agents, for llama.cpp '
            + '(CUDA, Metal, CPU), roughly 9x smaller than FP16 while keeping '
            + 'agentic tool calling quality.' + chr(10)
        )
        out = F.hf_card_clean(card)
        self.assertTrue(out.startswith('A 27B ternary model'))
        self.assertNotIn('Discord', out)

    def test_cleaned_text_still_judged_thin_if_short(self):
        # 剥完只剩几十个字符也算薄（is_thin_evidence 是唯一标准）
        from summarize import is_thin_evidence
        self.assertTrue(is_thin_evidence(F.hf_card_clean(TEMPLATE_ONLY_CARD)))


class TestHuggingFaceFetchDegradation(unittest.TestCase):
    def test_model_id_parse(self):
        self.assertEqual(F._hf_model_id("https://huggingface.co/org/model"),
                         "org/model")
        self.assertEqual(F._hf_model_id("https://www.qbitai.com/x"), "")
        self.assertEqual(F._hf_model_id(""), "")

    def test_all_requests_fail_returns_empty(self):
        import requests
        orig = requests.get

        def boom(*a, **kw):
            raise requests.exceptions.Timeout("simulated")
        requests.get = boom
        try:
            self.assertEqual(F.hf_card_text("https://huggingface.co/o/m", timeout=1), "")
        finally:
            requests.get = orig

    def test_404_then_no_carddata_returns_empty(self):
        import requests

        class R:
            status_code = 404
            text = ""

            def json(self):
                return {"cardData": {"license": "mit"}}
        orig = requests.get
        requests.get = lambda *a, **kw: R()
        try:
            self.assertEqual(F.hf_card_text("https://huggingface.co/o/m", timeout=1), "")
        finally:
            requests.get = orig

    def test_404_falls_back_to_carddata_text(self):
        import requests

        class R:
            status_code = 404
            text = ""

            def json(self):
                return {"cardData": {"license": "mit",
                                     "description": "A speech model that separates "
                                                    "voice from background noise in calls."}}
        orig = requests.get
        requests.get = lambda *a, **kw: R()
        try:
            out = F.hf_card_text("https://huggingface.co/o/m", timeout=1)
            self.assertIn("speech model", out)
        finally:
            requests.get = orig


class TestSourceDispatch(unittest.TestCase):
    def test_hf_goes_to_card_others_to_article(self):
        orig_a, orig_h = (F.article_text, F.article_excerpt), F.hf_card_text
        F.article_text = lambda u, m=500, t=8: "ARTICLE:" + u
        seen = {}
        F.article_excerpt = lambda u, title="", m=900, t=8: (
            seen.setdefault("title", title) or "ARTICLE:" + u)
        F.hf_card_text = lambda u, m=500, t=8: "CARD:" + u
        try:
            self.assertTrue(F._source_text(
                {"source": "HuggingFace 热门模型",
                 "url": "https://huggingface.co/o/m"}).startswith("CARD:"))
            self.assertTrue(F._source_text(
                {"source": "量子位", "url": "https://www.qbitai.com/1.html"}
            ).startswith("ARTICLE:"))
            # 关键：标题要传给截断器，才能挑到相关段落
            self.assertEqual(seen.get("title"), "")
        finally:
            (F.article_text, F.article_excerpt), F.hf_card_text = orig_a, orig_h


if __name__ == "__main__":
    unittest.main(verbosity=2)
