"""小红书「分享文案」入库前的正文有效性判定。

用数据库里实际存进去的那两条原文做用例：它们就是「分享成功但检索永远 0 条」的样本。
"""
import unittest

from app.services import text_quality as tq

# 实测原文①：小红书分享保温杯笔记复制出来的内容（只有标题 + 口令 + 链接）
SHARE_BOTTLE = (
    "5 【Mark🤎｜存一些实用又貌美的保温杯 - 一只呆呆萍 | 小红书 - 你的生活兴趣社区】 "
    "😆 r8iJoqLqkXLOBlV 😆 "
    "https://www.xiaohongshu.com/discovery/item/6ac3499c00000000120378f2?source=webshare"
)

# 实测原文②：另一条分享文案（内容与卖货无关，同样没有正文）
SHARE_OTHER = (
    "82 【美国丧尸街，实地探访毒窟，这里很多人走路像丧尸一样丧尸 费城 美国 @小雪环球 "
    "- 朱游侠（在纽约） | 小红书 - 你的生活兴趣社区】 😆 NHK0Zd9hJDhjU1T 😆 "
    "https://www.xiaohongshu.com/discovery/item/6afbd87f00000000"
)

BODY = (
    "买保温杯我只看三件事：保温时长、杯口口径、密封性。"
    "实测早上八点倒进去的 95 度热水，下午四点还有 61 度，日常通勤完全够用。"
    "杯口 5.5 公分，单手能塞冰块，洗起来也方便。"
)


class LinkOnlyRejected(unittest.TestCase):
    def test_real_share_text_is_rejected(self):
        for raw in (SHARE_BOTTLE, SHARE_OTHER):
            ok, reason, _ = tq.assess(raw)
            self.assertFalse(ok, "分享文案没有正文，必须拒绝入库")
            self.assertIn("没有笔记正文", reason)

    def test_pure_url_is_rejected(self):
        ok, reason, _ = tq.assess("https://www.xiaohongshu.com/discovery/item/6ac3499c")
        self.assertFalse(ok)
        self.assertIn("没有笔记正文", reason)

    def test_empty_is_rejected(self):
        ok, _, _ = tq.assess("   ")
        self.assertFalse(ok)


class ShareWithBodyAccepted(unittest.TestCase):
    def test_share_text_plus_body_keeps_body_only(self):
        ok, reason, cleaned = tq.assess(SHARE_BOTTLE + "\n" + BODY)
        self.assertTrue(ok, reason)
        self.assertIn("保温时长", cleaned)
        self.assertNotIn("http", cleaned)
        self.assertNotIn("r8iJoqLqkXLOBlV", cleaned)
        self.assertNotIn("【", cleaned)
        # 点赞数这类纯数字前缀也要去掉
        self.assertFalse(cleaned.lstrip().startswith("5 "))

    def test_plain_typed_text_accepted(self):
        ok, reason, cleaned = tq.assess(BODY)
        self.assertTrue(ok, reason)
        self.assertEqual(cleaned, BODY)


class NoiseStripping(unittest.TestCase):
    def test_english_words_survive(self):
        """口令识别要求同时含大写和数字，正常英文单词必须保留。"""
        cleaned = tq.strip_share_noise("beautiful comfortable waterproof design")
        self.assertIn("beautiful", cleaned)
        self.assertIn("comfortable", cleaned)

    def test_share_token_removed(self):
        cleaned = tq.strip_share_noise("笔记 😆 r8iJoqLqkXLOBlV 😆 结束")
        self.assertNotIn("r8iJoqLqkXLOBlV", cleaned)

    def test_body_char_count_ignores_punctuation(self):
        self.assertEqual(tq.body_chars("你好，世界！abc"), 7)


if __name__ == "__main__":
    unittest.main()
