"""运营问询意图单测：规则必须确定、可解释，不靠模型猜。"""
import unittest

from app.services import ops_intent


class OpsIntentTest(unittest.TestCase):
    def test_alerts_wins_over_stock(self):
        """「有多少紧急的」必须进预警统计，不能被「多少」带去库存。"""
        for q in ("有多少紧急的", "现在缺货的有几个", "哪些要补货", "库存告急的有吗"):
            self.assertEqual(ops_intent.detect(q), "alerts", q)

    def test_stock_and_orders_reviews(self):
        self.assertEqual(ops_intent.detect("保温杯还有多少货"), "stock")
        self.assertEqual(ops_intent.detect("这个月订单怎么样"), "orders")
        self.assertEqual(ops_intent.detect("最近差评多吗"), "reviews")
        self.assertEqual(ops_intent.detect("全店整体情况"), "overview")

    def test_product_detail_fallback(self):
        self.assertEqual(ops_intent.detect("保温杯的详细情况"), "product")
        self.assertEqual(ops_intent.detect("露营椅"), "product")

    def test_customer_voice_is_rejected(self):
        for q in ("我要退款", "帮我改地址", "转人工", "快递到哪了"):
            self.assertEqual(ops_intent.detect(q), "unsupported", q)

    def test_empty_question(self):
        self.assertEqual(ops_intent.detect(""), "overview")
        self.assertEqual(ops_intent.detect("   "), "overview")

    def test_match_product_reuses_customer_matcher(self):
        products = [("p-1", "便携折叠露营椅"), ("p-2", "316不锈钢保温杯")]
        self.assertEqual(ops_intent.match_product("露营椅还有多少货", products)[0], "p-1")
        self.assertEqual(ops_intent.match_product("保温杯的详细情况", products)[0], "p-2")
        self.assertIsNone(ops_intent.match_product("今天天气", products))

    def test_parse_limit(self):
        self.assertEqual(ops_intent.parse_limit("有哪些紧急的"), 5)
        self.assertEqual(ops_intent.parse_limit("列 10 个紧急的"), 10)
        self.assertEqual(ops_intent.parse_limit("看前3款"), 3)
        self.assertEqual(ops_intent.parse_limit("列 999 个"), 20)  # 上限封顶
        # 型号里的数字不能当条数
        self.assertEqual(ops_intent.parse_limit("316 保温杯怎么样"), 5)


if __name__ == "__main__":
    unittest.main()
