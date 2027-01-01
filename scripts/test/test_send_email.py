#!/usr/bin/env python3
"""send_email.py 的 HTML 转义、URL 白名单与页脚链接测试。"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import send_email as E  # noqa: E402

DEFAULT_SITE = "https://pixelmonkeyme.github.io/ai-daily-radar/"


def make_report(item=None, summary=None, ai_enabled=True):
    return {
        "date": "2026-01-01",
        "items": [item or {
            "title": "normal",
            "url": "https://example.com",
            "source": "HN",
            "brief": "plain",
        }],
        "ai_enabled": ai_enabled,
        "summary": summary,
    }


class EscapingTest(unittest.TestCase):
    def test_title_script_and_quotes_escaped(self):
        item = {
            "title": "<script>alert(1)</script> it's \"danger\"",
            "url": "https://example.com",
            "source": "HN",
            "brief": "b",
        }
        out = E.build_email_html(make_report(item))
        self.assertNotIn("<script>alert(1)</script>", out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", out)
        self.assertIn("it&#x27;s &quot;danger&quot;", out)

    def test_brief_escaped(self):
        item = {
            "title": "t",
            "url": "https://example.com",
            "source": "HN",
            "brief": "<script>alert('b')</script> \"q\" 's'",
        }
        out = E.build_email_html(make_report(item, ai_enabled=False))
        self.assertNotIn("<script>alert('b')</script>", out)
        self.assertIn("&lt;script&gt;alert(&#x27;b&#x27;)&lt;/script&gt;", out)
        self.assertIn("&quot;q&quot; &#x27;s&#x27;", out)

    def test_summary_fields_escaped(self):
        payload = "<script>alert('s')</script> \"dq\" 'sq'"
        summary = {
            "overview": payload,
            "conclusions": [payload],
            "industry_use": payload,
            "risks": payload,
        }
        out = E.build_email_html(make_report(summary=summary))
        self.assertNotIn("<script>", out)
        escaped = "&lt;script&gt;alert(&#x27;s&#x27;)&lt;/script&gt; &quot;dq&quot; &#x27;sq&#x27;"
        # overview + 1 conclusion + industry_use + risks
        self.assertEqual(out.count(escaped), 4)

    def test_item_detail_fields_escaped(self):
        item = {
            "title": "t",
            "url": "https://example.com",
            "source": "<b>src</b>",
            "what": "<script>w</script>",
            "industry_use": "\"iu\"",
            "capability": "'cap'",
            "assessment": "<img src=x>",
            "risk": "r&d",
        }
        out = E.build_email_html(make_report(item))
        self.assertNotIn("<script>w</script>", out)
        self.assertNotIn("<img src=x>", out)
        self.assertIn("&lt;script&gt;w&lt;/script&gt;", out)
        self.assertIn("&lt;b&gt;src&lt;/b&gt;", out)
        self.assertIn("&quot;iu&quot;", out)
        self.assertIn("&#x27;cap&#x27;", out)
        self.assertIn("r&amp;d", out)


class SafeUrlTest(unittest.TestCase):
    def test_javascript_url_neutralized(self):
        item = {"title": "t", "url": "javascript:alert(1)", "source": "HN", "brief": "b"}
        out = E.build_email_html(make_report(item, ai_enabled=False))
        self.assertIn('href="#"', out)
        self.assertNotIn("javascript:alert(1)", out)

    def test_data_and_relative_url_neutralized(self):
        for bad in ["data:text/html,<script>", "//evil.com", "/local", "", "  ", "ftp://x"]:
            item = {"title": "t", "url": bad, "source": "HN", "brief": "b"}
            out = E.build_email_html(make_report(item, ai_enabled=False))
            self.assertIn('href="#"', out)

    def test_http_and_https_allowed(self):
        for good in ["http://example.com/a", "https://example.com/?a=1&b=2"]:
            self.assertNotEqual(E._safe_url(good), "#")

    def test_safe_url_escapes_quotes(self):
        out = E._safe_url('https://example.com/"onmouseover="alert(1)')
        self.assertNotIn('"onmouseover', out)
        self.assertIn("&quot;", out)

    def test_quotes_in_http_url_escaped_in_href(self):
        item = {"title": "t", "url": 'https://example.com/"onclick="x', "source": "HN", "brief": "b"}
        out = E.build_email_html(make_report(item, ai_enabled=False))
        self.assertNotIn('"onclick="x', out)


class FooterTest(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("SITE_URL", None)

    def test_default_footer_link(self):
        os.environ.pop("SITE_URL", None)
        out = E.build_email_html(make_report(ai_enabled=False))
        self.assertIn(f'<a href="{DEFAULT_SITE}">查看完整日报</a>', out)
        self.assertNotIn("https://github.com", out)

    def test_site_url_env_override(self):
        os.environ["SITE_URL"] = "https://example.org/daily/"
        out = E.build_email_html(make_report(ai_enabled=False))
        self.assertIn('<a href="https://example.org/daily/">查看完整日报</a>', out)

    def test_site_url_env_invalid_neutralized(self):
        os.environ["SITE_URL"] = "javascript:alert(1)"
        out = E.build_email_html(make_report(ai_enabled=False))
        self.assertIn('<a href="#">查看完整日报</a>', out)
        self.assertNotIn("javascript:alert(1)", out)


class MainFileHandleTest(unittest.TestCase):
    def test_main_closes_file(self):
        import tempfile
        import json
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "2026-02-02.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(make_report(ai_enabled=False), f)
            opened = []
            real_open = open

            def tracking_open(*args, **kwargs):
                fh = real_open(*args, **kwargs)
                opened.append(fh)
                return fh

            with mock.patch.object(E, "REPORTS_DIR", d), \
                    mock.patch.object(E, "send_email") as sent, \
                    mock.patch("builtins.open", side_effect=tracking_open):
                E.main()
            self.assertTrue(sent.called)
            self.assertTrue(opened)
            self.assertTrue(all(fh.closed for fh in opened))


if __name__ == "__main__":
    unittest.main()
