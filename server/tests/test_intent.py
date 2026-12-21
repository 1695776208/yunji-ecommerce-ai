"""客服意图分流测试：锁住「还有货嘛」不该走 RAG 这个具体缺陷。"""
import unittest

from app.services import intent

PRODUCTS = [
    ("p-001", "便携折叠露营椅 户外轻量座椅"),
    ("p-002", "316 不锈钢保温杯 500ml"),
    ("p-006", "大容量双肩通勤包 防泼水"),
]


class TestDetect(unittest.TestCase):
    def test_stock_question(self):
        self.assertEqual(intent.detect("还有货嘛"), "stock")
        self.assertEqual(intent.detect("这个还有库存吗"), "stock")

    def test_price_question(self):
        self.assertEqual(intent.detect("多少钱"), "price")

    def test_spec_question(self):
        self.assertEqual(intent.detect("容量多大"), "spec")

    def test_logistics_and_aftersale(self):
        self.assertEqual(intent.detect("什么时候发货"), "logistics")
        self.assertEqual(intent.detect("可以退货吗"), "aftersale")

    def test_knowledge_question(self):
        self.assertEqual(intent.detect("316 和 304 内胆有什么区别"), "knowledge")

    def test_compare_wins_over_spec(self):
        """既含规格词又含对比词 → 知识型，不能按查参数处理。"""
        self.assertEqual(intent.detect("这个材质跟别家有什么区别"), "knowledge")

    def test_empty_is_knowledge(self):
        self.assertEqual(intent.detect(""), "knowledge")


class TestMatchProduct(unittest.TestCase):
    def test_match_short_name_to_long_title(self):
        hit = intent.match_product("露营椅多少钱", PRODUCTS)
        self.assertIsNotNone(hit, "「露营椅」应命中「便携折叠露营椅 户外轻量座椅」")
        self.assertEqual(hit[0], "p-001")

    def test_match_within_longer_sentence(self):
        hit = intent.match_product("你们这个保温杯还有货嘛", PRODUCTS)
        self.assertEqual(hit[0] if hit else None, "p-002")

    def test_no_match_for_unrelated(self):
        self.assertIsNone(intent.match_product("什么时候发货", PRODUCTS))

    def test_needs_product_context(self):
        self.assertTrue(intent.needs_product_context("stock"))
        self.assertFalse(intent.needs_product_context("knowledge"))


if __name__ == "__main__":
    unittest.main()
