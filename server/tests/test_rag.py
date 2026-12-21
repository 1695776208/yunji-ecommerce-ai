"""检索相关性的确定性测试：只测纯函数部分，不依赖 Milvus / 模型。

这些用例锁的是「为什么以前会召回别的商品」这个具体缺陷：
单字集合会把无关文本判成相关，二元组不会。
"""
import unittest

from app.services import rag


class TestBigrams(unittest.TestCase):
    def test_bigram_rejects_shared_common_chars(self):
        """「保温杯」与「露营椅」共用的常见字不应造成相关。"""
        q = rag._bigrams("保温杯")
        text = rag._bigrams("露营椅种草｜打工人的周末自救指南，座椅的重量是 2.1 公斤")
        self.assertFalse(q & text, f"不应有公共二元组，实际：{q & text}")

    def test_bigram_matches_real_word(self):
        q = rag._bigrams("保温杯")
        text = rag._bigrams("保温杯测评｜316 内胆到底值不值")
        self.assertTrue(q & text)

    def test_keyword_score_is_bounded(self):
        s = rag.keyword_score("露营椅承重", "这把折叠露营椅的承重标 150 公斤")
        self.assertGreater(s, 0)
        self.assertLessEqual(s, 1.0)

    def test_keyword_score_zero_for_unrelated(self):
        s = rag.keyword_score("保温杯", "宠物饮水机静音款，三重滤芯")
        self.assertEqual(s, 0.0)

    def test_empty_text_is_safe(self):
        self.assertEqual(rag.keyword_score("", ""), 0.0)
        self.assertEqual(rag._bigrams(""), set())


class TestThreshold(unittest.TestCase):
    def test_threshold_above_measured_noise(self):
        """实测噪声上界 0.524、命中下界 0.614，门槛必须落在两者之间。"""
        self.assertGreater(rag.MIN_VECTOR_SCORE, 0.524, "门槛低于噪声上界，会召回无关条目")
        self.assertLess(rag.MIN_VECTOR_SCORE, 0.614, "门槛高于命中下界，会漏掉正确答案")

    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(rag.VECTOR_WEIGHT + rag.KEYWORD_WEIGHT, 1.0, places=6)

    def test_gap_rule_is_a_fraction(self):
        self.assertTrue(0 < rag.REL_GAP < 1)


class TestSplit(unittest.TestCase):
    def test_long_text_splits_into_multiple_chunks(self):
        text = "这是一句测试文案。" * 80
        pieces = rag.split_text(text)
        self.assertGreater(len(pieces), 1, "长文必须切成多块，否则演示不到分块检索")

    def test_short_text_single_chunk(self):
        self.assertEqual(len(rag.split_text("短句一条。")), 1)

    def test_empty_text_no_chunk(self):
        self.assertEqual(rag.split_text(""), [])


if __name__ == "__main__":
    unittest.main()
