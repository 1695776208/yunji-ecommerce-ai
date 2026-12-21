"""情感基线单测：多字词必须能命中，否定必须翻转，重叠不能互相抵消。"""
import unittest

from app.services import sentiment


class SentimentTest(unittest.TestCase):
    def test_multi_char_words_hit(self):
        """词表里的多字词必须生效——逐字扫描的实现会漏掉「破损」。"""
        self.assertEqual(sentiment.classify("包装破损严重"), "负向")
        self.assertEqual(sentiment.classify("有色差"), "负向")
        self.assertEqual(sentiment.classify("很失望"), "负向")

    def test_negation_flips(self):
        self.assertEqual(sentiment.classify("不满意"), "负向")
        self.assertEqual(sentiment.classify("不好用"), "负向")

    def test_overlap_not_cancelled(self):
        """「不好」必须只算一次负向，不能同时算「好」抵消成中性。"""
        self.assertEqual(sentiment.classify("不好"), "负向")

    def test_positive(self):
        self.assertEqual(sentiment.classify("质量很好很满意"), "正向")
        self.assertEqual(sentiment.classify("物流很快"), "正向")

    def test_neutral(self):
        self.assertEqual(sentiment.classify("一般般吧"), "中性")
        self.assertEqual(sentiment.classify(""), "中性")
        self.assertEqual(sentiment.classify("   "), "中性")

    def test_tie_is_neutral(self):
        self.assertEqual(sentiment.classify("质量好但物流慢"), "中性")


if __name__ == "__main__":
    unittest.main()
