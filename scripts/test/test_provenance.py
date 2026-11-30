#!/usr/bin/env python3
"""逐句出处核对：能否在原文里找到对应。

校准结论（153 句有原文可核的真实数据）：
  - 纯字符重合度不可用：能抓到 V2X 那句的阈值(0.06)，会把 78% 的句子判成无源
  - 锚点法：只判「句中具体实体/技术词，原文一个都没有」→ 触发率 2.6%，且全部为真
"""
import os
import sys
import unittest

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(SCRIPT_DIR))

import summarize as S  # noqa: E402

FREIGHT = ("货运自动驾驶，正在由细分赛道变成兵家必争。以嬴彻科技为例，其前装量产智能重卡运营里程"
           "突破12亿公里，成本随规模摊薄，模型迭代依赖真实里程数据。原本深耕乘用车的团队开始切入商用车赛道。")


class TestUnsourced(unittest.TestCase):
    """必须判为无源"""

    def test_v2x_case(self):
        # 用户报的原案：原文零次出现路侧/车路云
        sent = ("对智慧高速建设有间接参考价值——其车路协同数据、长距离高精度定位、"
                "边缘计算部署经验可迁移至交通基础设施智能化。")
        r = S.sentence_provenance(sent, FREIGHT)
        self.assertEqual(r["level"], "unsourced")
        self.assertIn("车路协同", r["missing"])
        self.assertTrue(r["missing"])

    def test_bim_added_by_model(self):
        sent = "支持图文理解，可辅助生成成本偏差分析摘要、识别签证单关键字段、解释 BIM 截图等。"
        r = S.sentence_provenance(sent, FREIGHT)
        self.assertEqual(r["level"], "unsourced")
        self.assertIn("BIM", r["missing"])

    def test_empty_evidence_is_unsourced(self):
        r = S.sentence_provenance("任何一句", "")
        self.assertEqual(r["level"], "unsourced")
        self.assertIn("无从核对", r["why"])


class TestSourced(unittest.TestCase):
    """不许误标"""

    def test_paraphrase_without_anchors(self):
        # 无专有名词的判断句：不判无源（否则 78% 的句子都会中招）
        r = S.sentence_provenance("成本随规模摊薄，对成本核算有参考价值。", FREIGHT)
        self.assertEqual(r["level"], "sourced")

    def test_anchor_present_in_source(self):
        r = S.sentence_provenance("以嬴彻科技为例，12 亿公里的运营里程说明了规模效应。", FREIGHT)
        self.assertEqual(r["level"], "sourced")

    def test_english_term_present(self):
        ev = "A Diffusers bundle for native-resolution enhancement with BIM export."
        r = S.sentence_provenance("支持 BIM 导出，可对接建模流程。", ev)
        self.assertEqual(r["level"], "sourced")

    def test_number_anchor_not_used(self):
        # 数字派生写法不同（29000 vs 2.9 万），不能当锚点
        r = S.sentence_provenance("热度高（2.9 万星）。", FREIGHT)
        self.assertEqual(r["level"], "sourced")


class TestCalibrationData(unittest.TestCase):
    """守卫校准结论：纯重合度在这批数据上不可用"""

    def test_coverage_is_useless_here(self):
        gs = S._char_grams("成熟度不确定，热度有限。")
        gsrc = S._char_grams(FREIGHT)
        cov = len(gs & gsrc) / len(gs)
        self.assertLess(cov, 0.1)      # 正确内容的重合度也很低 → 不能用重合度判定


if __name__ == "__main__":
    unittest.main(verbosity=2)
