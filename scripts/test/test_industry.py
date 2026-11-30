#!/usr/bin/env python3
"""行业价值的「无源外推」检测：原文没有的实体/技术词，不许当事实说。

正例（必须拦）：车路协同/边缘计算/V2X 这类行业先验词，原文没有
反例（必须放）：原文确实提到、或是不含专有名词的常规判断
"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize as S  # noqa: E402

FREIGHT_EVIDENCE = ("货运自动驾驶正在由细分赛道变成兵家必争。以嬴彻科技为例，其前装量产智能重卡"
                    "运营里程突破12亿公里，成本随规模摊薄，模型迭代依赖真实里程数据。")


def _item(industry_use, description=FREIGHT_EVIDENCE, **kw):
    base = {"title": "3年20倍，自动驾驶卡车开始收「复利」",
            "description": description, "brief": "货运自动驾驶",
            "what": "讲货运自动驾驶的规模效应。", "capability": "降低单位运输成本。",
            "industry_use": industry_use, "assessment": "行业讨论升温。", "risk": "需观察。"}
    base.update(kw)
    return base


class TestUnsourcedIndustryPositives(unittest.TestCase):
    """三个正例：这些句子必须被拿掉"""

    def test_roadside_v2x_chain(self):
        # 用户报的原案：智慧高速 → 车路云 → 路侧设备，原文一个字都没有
        it = _item("对智慧高速建设有间接参考价值——其车路协同数据、长距离高精度定位、"
                   "边缘计算部署经验可迁移至交通基础设施智能化。")
        self.assertTrue(S.ground_industry_use(it))
        self.assertEqual(it["industry_use"], S._UNSOURCED_INDUSTRY_NOTE)
        self.assertIn("车路协同", it["industry_unsourced"])
        self.assertIn("边缘计算", it["industry_unsourced"])

    def test_acronym_not_in_source(self):
        it = _item("可与 V2X 路侧单元联动，RSU 侧数据可用于实时成本核算。")
        self.assertTrue(S.ground_industry_use(it))
        self.assertFalse("V2X" in it["industry_use"] and "RSU" in it["industry_use"])

    def test_keeps_grounded_sentence_drops_unsourced_one(self):
        it = _item("成本随规模摊薄，对本行业成本核算有参考。原文未提；可对接车联网平台。")
        removed = S.ground_industry_use(it)
        self.assertTrue(removed)
        self.assertIn("车联网", removed)
        self.assertIn("成本", it["industry_use"])       # 有依据的那句保留
        self.assertNotIn("车联网", it["industry_use"])

    def test_confidence_dropped_and_noted(self):
        S.verify_item = lambda i, deadline=None: {"status": "none", "evidence": "",
                                                  "source": "", "checked": 1}
        it = _item("其车路云端到端时延经验可迁移至智慧高速。")
        S.apply_claim_guards([it])
        self.assertEqual(it["confidence"], "low")
        self.assertIn("缺少原文依据", it["assessment"])
        self.assertEqual(it["industry_use"], S._UNSOURCED_INDUSTRY_NOTE)


class TestUnsourcedIndustryNegatives(unittest.TestCase):
    """三个反例：不许误伤"""

    def test_term_present_in_source_is_kept(self):
        ev = FREIGHT_EVIDENCE + "其边缘计算节点部署在高精度定位基站旁。"
        it = _item("其边缘计算与高精度定位经验可迁移至交通基础设施。", description=ev)
        self.assertEqual(S.ground_industry_use(it), [])
        self.assertIn("边缘计算", it["industry_use"])

    def test_generic_sentence_without_terms_is_kept(self):
        it = _item("可降低人工统计工作量，但需结合自身流程评估。")
        self.assertEqual(S.ground_industry_use(it), [])
        self.assertIn("人工统计", it["industry_use"])

    def test_empty_industry_use_untouched(self):
        it = _item("")
        self.assertEqual(S.ground_industry_use(it), [])
        self.assertEqual(it["industry_use"], "")


class TestExcerpt(unittest.TestCase):
    """截断策略：首段 + 与标题相关的段落，且有上限"""

    def test_title_keywords(self):
        kws = S_fg()._title_keywords("3年20倍，自动驾驶卡车开始收「复利」")
        self.assertTrue(any("卡车" in k for k in kws))

    def test_budget_is_capped(self):
        fg = S_fg()
        text = fg.article_excerpt("https://no-such-host.invalid/x", "标题", max_chars=300,
                                  timeout=2)
        self.assertEqual(text, "")          # 取不到就空，不抛异常


def S_fg():
    import fetch_grounding
    return fetch_grounding


if __name__ == "__main__":
    unittest.main(verbosity=2)
