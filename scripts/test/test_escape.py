#!/usr/bin/env python3
"""LLM 输出转义（RSI 规则 R-004：LLM 输出未转义导致 XSS）。

背景：2026-11-13 代码审查时发现两处 LLM 输出未转义，直接拼进 HTML。
规则写进文档之后，靠"记得检查"是管不住的——所以在这里把它变成 CI 里的一道闸门：
只要 esc() / og_meta() 哪天真被改坏，scripts/test.sh（现由推送 main 的 CI 跑）立刻变红。
"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import build_site as B  # noqa: E402

PAYLOADS = [
    "<script>alert('xss')</script>",
    "<img src=x onerror=alert(1)>",
    "<iframe src=javascript:alert(1)></iframe>",
    "</div><script>steal()</script><div>",
]


class EscTest(unittest.TestCase):
    def test_script_tags_are_escaped(self):
        for p in PAYLOADS:
            out = B.esc(p)
            self.assertNotIn("<script", out.lower(), "未转义的 script：%s" % p)
            self.assertNotIn("<img", out.lower(), "未转义的 img：%s" % p)
            self.assertNotIn("<iframe", out.lower(), "未转义的 iframe：%s" % p)

    def test_angle_brackets_become_entities(self):
        self.assertEqual(B.esc("<b>粗</b>"), "&lt;b&gt;粗&lt;/b&gt;")

    def test_empty_and_none(self):
        self.assertEqual(B.esc(None), "")
        self.assertEqual(B.esc(""), "")

    def test_quotes_escaped_inside_attributes(self):
        """og_meta 把内容放进 content="..."，引号必须被转义，否则可以逃出属性。"""
        evil = '" onmouseover="alert(1)'
        html = B.og_meta(evil, evil)
        self.assertNotIn('" onmouseover="', html, "属性逃逸：%s" % html)

    def test_og_meta_never_leaks_raw_tags(self):
        html = B.og_meta("<script>alert(1)</script>", "<b>x</b>")
        self.assertNotIn("<script", html.lower())
        self.assertNotIn("<b>", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
