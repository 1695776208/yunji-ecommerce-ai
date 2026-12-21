"""客服辅助逻辑测试：高频词统计必须是确定性的、不产生碎片。"""
import unittest

from app.api.chat import top_keywords


class TestTopKeywords(unittest.TestCase):
    def test_no_overlapping_fragments(self):
        """同一条消息里不能同时产出「露营椅 / 营椅能 / 椅能承」。"""
        words = [k["word"] for k in top_keywords(["露营椅能承重多少"], limit=10)]
        self.assertIn("露营椅", words)
        for frag in ("营椅能", "椅能承"):
            self.assertNotIn(frag, words, f"不应出现重叠碎片：{frag}")

    def test_counts_repeat(self):
        res = top_keywords(["保温杯还有吗", "保温杯多少钱"], limit=10)
        hit = [k for k in res if k["word"] == "保温杯"]
        self.assertTrue(hit, res)
        self.assertEqual(hit[0]["count"], 2)

    def test_stop_words_filtered(self):
        words = [k["word"] for k in top_keywords(["什么都不可以怎么办"], limit=10)]
        self.assertFalse([w for w in words if any(s in w for s in ("什么", "可以", "怎么"))], words)

    def test_short_text_is_safe(self):
        self.assertEqual(top_keywords(["好"]), [])
        self.assertEqual(top_keywords([]), [])


if __name__ == "__main__":
    unittest.main()
