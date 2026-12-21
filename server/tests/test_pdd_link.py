"""拼多多链接解析：链接抽取与页面解析。

不联网：页面解析全部用本地 HTML 夹具，确保「解析逻辑」本身正确。
真实抓取会被拼多多反爬拦截，那是网络问题，不该让单测跟着红。
"""
from __future__ import annotations

import unittest

from app.services import pdd_link


GOODS_HTML = """<!DOCTYPE html><html><head><title>拼多多</title></head><body>
<script>
window.rawData = {"store":{"initDataObj":{"goods":{
  "goodsID": 1234567,
  "goodsName": "316 不锈钢保温杯 500ml 大容量",
  "thumbUrl": "https://img.pddpic.com/thumb.jpg",
  "minOnSaleGroupPrice": 2590,
  "minOnSaleNormalPrice": 4590,
  "sideSalesTip": "已拼1.2万件"
},"mall":{"mallName":"官方旗舰店"}}}};
</script></body></html>"""

NESTED_HTML = """<html><body><script>var x=1;window.rawData={"a":{"b":[
{"goods_id":"7654321","goods_name":"嵌套结构商品","priceInfo":{}},
{"goods_name":"缺ID的节点"}
]}};</script></body></html>"""

BLOCK_HTML = """<html><body><h1>访问异常</h1><p>请稍后重试</p></body></html>"""

NO_RAW_HTML = """<html><body><div>店铺首页</div></body></html>"""

NO_PRICE_HTML = """<html><body><script>window.rawData={
"store":{"initDataObj":{"goods":{"goodsID":999,"goodsName":"无价格商品"}}}};</script></body></html>"""


class ExtractTest(unittest.TestCase):
    def test_url_from_share_text(self):
        text = "【拼多多】316保温杯只要25.9 https://mobile.yangkeduo.com/goods.html?goods_id=1234567 复制打开"
        self.assertEqual(
            pdd_link.extract_url(text),
            "https://mobile.yangkeduo.com/goods.html?goods_id=1234567",
        )

    def test_url_trailing_punctuation_trimmed(self):
        text = "看这个（https://mobile.yangkeduo.com/goods.html?goods_id=8888888）。"
        url = pdd_link.extract_url(text)
        self.assertTrue(url.endswith("8888888"), url)

    def test_goods_id_variants(self):
        # 真实 goods_id 是 6~12 位数字；少于 5 位的视为误匹配（如分页参数）
        self.assertEqual(
            pdd_link.extract_goods_id("https://mobile.yangkeduo.com/goods.html?goods_id=1234567"),
            "1234567",
        )
        self.assertEqual(
            pdd_link.extract_goods_id("https://mobile.yangkeduo.com/goods2.html?goodsId=4567890"),
            "4567890",
        )
        self.assertEqual(
            pdd_link.extract_goods_id("https://mobile.yangkeduo.com/goods/7891234.html"),
            "7891234",
        )
        self.assertEqual(pdd_link.extract_goods_id("https://p.pinduoduo.com/abc"), "")


class ParseTest(unittest.TestCase):
    def test_parse_normal_page(self):
        item = pdd_link.parse_goods_page(GOODS_HTML)
        self.assertEqual(item["goodsId"], "1234567")
        self.assertEqual(item["title"], "316 不锈钢保温杯 500ml 大容量")
        self.assertEqual(item["price"], 25.9)
        self.assertEqual(item["normalPrice"], 45.9)
        self.assertEqual(item["salesTip"], "已拼1.2万件")
        self.assertEqual(item["platform"], "拼多多")
        self.assertEqual(item["warnings"], [])

    def test_parse_nested_and_missing_id(self):
        item = pdd_link.parse_goods_page(NESTED_HTML)
        self.assertEqual(item["goodsId"], "7654321")
        self.assertEqual(item["title"], "嵌套结构商品")

    def test_block_page_raises_with_hint(self):
        with self.assertRaises(pdd_link.LinkParseError) as ctx:
            pdd_link.parse_goods_page(BLOCK_HTML)
        self.assertIn("反爬", ctx.exception.hint)

    def test_no_raw_data_raises(self):
        with self.assertRaises(pdd_link.LinkParseError):
            pdd_link.parse_goods_page(NO_RAW_HTML)

    def test_missing_price_warns_but_keeps_item(self):
        item = pdd_link.parse_goods_page(NO_PRICE_HTML)
        self.assertEqual(item["price"], 0.0)
        self.assertTrue(item["warnings"])   # 明确告知需手动补价，而不是静默给 0


if __name__ == "__main__":
    unittest.main()
