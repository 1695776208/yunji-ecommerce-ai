"""客服意图分流与商品匹配的单测。

重点回归两个曾把客服答成「规则检索」的缺陷：
1. 「你好」被当成知识型问题，走进 RAG 后答「知识库里没有」；
2. 「露营椅还有货吗」匹配不到商品，反问「你想问的是哪一件」。
"""
from __future__ import annotations

import unittest

from app.services import intent

PRODUCTS = [
    ("p-001", "便携折叠露营椅 户外轻量座椅"),
    ("p-002", "316 不锈钢保温杯 500ml"),
    ("p-003", "冰丝防晒袖套 男女通用"),
    ("p-004", "厨房多功能切菜神器"),
]


class IntentDetectTest(unittest.TestCase):
    def test_social_greetings(self):
        for q in ("你好", "您好，在吗", "有人吗？", "谢谢啦", "拜拜", "你是谁"):
            self.assertEqual(intent.detect(q), "social", q)

    def test_greeting_with_business_question_is_not_social(self):
        self.assertEqual(intent.detect("你好，保温杯还有货吗"), "stock")
        self.assertEqual(intent.detect("在吗，我要退款"), "aftersale")

    def test_domain_intents(self):
        self.assertEqual(intent.detect("这个多少钱"), "price")
        self.assertEqual(intent.detect("多重啊"), "spec")
        self.assertEqual(intent.detect("什么时候发货"), "logistics")
        self.assertEqual(intent.detect("坏了能换吗"), "aftersale")

    def test_knowledge_hint_overrides_spec(self):
        self.assertEqual(intent.detect("316 和 304 有什么区别"), "knowledge")
        self.assertEqual(intent.detect("保温杯容量多大，选哪个好"), "knowledge")

    def test_empty_is_knowledge(self):
        self.assertEqual(intent.detect(""), "knowledge")
        self.assertEqual(intent.detect("   "), "knowledge")


class ProductMatchTest(unittest.TestCase):
    def test_short_question_with_question_words(self):
        """短问句 + 大量问句噪声词，必须仍能匹配到商品。"""
        got = intent.match_product("露营椅还有货吗", PRODUCTS)
        self.assertIsNotNone(got)
        self.assertEqual(got[0], "p-001")

    def test_plain_name(self):
        self.assertEqual(intent.match_product("保温杯多少钱", PRODUCTS)[0], "p-002")
        self.assertEqual(intent.match_product("防晒袖套还有吗", PRODUCTS)[0], "p-003")

    def test_no_product(self):
        self.assertIsNone(intent.match_product("你们几点下班", PRODUCTS))
        self.assertIsNone(intent.match_product("你好", PRODUCTS))

    def test_rank_returns_multiple(self):
        ranked = intent.rank_products("保温杯和袖套哪个好", PRODUCTS, limit=3)
        self.assertTrue(1 <= len(ranked) <= 3)

    def test_cross_contamination(self):
        """问露营椅不能被保温杯抢走（长标题不能靠二元组噪声取胜）。"""
        ranked = intent.rank_products("露营椅能承重多少", PRODUCTS)
        self.assertEqual(ranked[0][0], "p-001")


class ProductContextTest(unittest.TestCase):
    def test_needs_context(self):
        self.assertTrue(intent.needs_product_context("stock"))
        self.assertTrue(intent.needs_product_context("price"))
        self.assertFalse(intent.needs_product_context("logistics"))
        self.assertFalse(intent.needs_product_context("social"))


if __name__ == "__main__":
    unittest.main()
