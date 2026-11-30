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
        self.orig = F.article_text
        self.calls = []

    def tearDown(self):
        F.article_text = self.orig

    def _patch(self, fn):
        def wrapper(url, max_chars=500, timeout=8):
            self.calls.append(url)
            return fn(url, max_chars, timeout)
        F.article_text = wrapper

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
