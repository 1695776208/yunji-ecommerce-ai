"""拼多多开放平台客户端：签名、金额、归一化的回归测试。

签名算法写错的表现是「本地一切正常，线上一直 30001 签名错误」，
所以这里用独立方式重算一遍签名串，锁住拼接顺序与大小写。
"""
from __future__ import annotations

import asyncio
import hashlib
import unittest
from unittest import mock

from app.config import settings
from app.services import pdd_client


class SignTest(unittest.TestCase):
    def test_sign_matches_independent_construction(self):
        params = {"type": "pdd.ddk.goods.search", "keyword": "保温杯", "page": 1}
        expected = hashlib.md5(
            ("SEC" + "".join(f"{k}{v}" for k, v in sorted(params.items())) + "SEC").encode()
        ).hexdigest().upper()
        self.assertEqual(pdd_client.sign(params, "SEC"), expected)

    def test_param_order_does_not_matter(self):
        a = pdd_client.sign({"b": "2", "a": "1"}, "s")
        b = pdd_client.sign({"a": "1", "b": "2"}, "s")
        self.assertEqual(a, b)

    def test_bool_serialized_lowercase(self):
        # 拼多多按字符串签名，Python 的 True 必须变成 "true"，否则网关认为参数不一致
        self.assertEqual(pdd_client._param_value(True), "true")
        self.assertEqual(pdd_client._param_value(False), "false")

    def test_sign_excludes_existing_sign(self):
        with_sign = pdd_client.sign({"a": "1", "sign": "SHOULD_NOT_MATTER"}, "s")
        without = pdd_client.sign({"a": "1"}, "s")
        self.assertEqual(with_sign, without)


class AmountTest(unittest.TestCase):
    def test_fen_to_yuan(self):
        self.assertEqual(pdd_client.fen_to_yuan(1990), 19.9)
        self.assertEqual(pdd_client.fen_to_yuan(1), 0.01)

    def test_dirty_values_are_zero_not_guessed(self):
        for bad in (None, "", "abc", -100, {}):
            self.assertEqual(pdd_client.fen_to_yuan(bad), 0.0, msg=repr(bad))


class ErrorHintTest(unittest.TestCase):
    def test_non_ddk_error_points_to_binding_not_permission(self):
        payload = {
            "error_response": {
                "error_code": 50001,
                "error_msg": "非多多客，请检查 duoId 是否绑定 clientId",
            }
        }
        with self.assertRaises(pdd_client.PddError) as ctx:
            pdd_client._raise_from_error(payload)
        self.assertIn("third-party/rank", ctx.exception.hint)
        self.assertIn("同一手机号", ctx.exception.hint)
        self.assertNotIn("接口权限不足", ctx.exception.hint)

    def test_missing_pid_error_points_to_registration(self):
        payload = {
            "error_response": {
                "error_code": 50001,
                "error_msg": "未传入已经授权备案过的相关参数(pid/custom_parameters)",
            }
        }
        with self.assertRaises(pdd_client.PddError) as ctx:
            pdd_client._raise_from_error(payload)
        self.assertIn("/api/collect/pdd/authority", ctx.exception.hint)
        self.assertIn("确认授权", ctx.exception.hint)
        self.assertIn("授权备案", ctx.exception.hint)

    def test_param_validation_error_not_mislabeled_as_permission(self):
        payload = {
            "error_response": {
                "error_code": 50001,
                "error_msg": "参数校验失败：pageSize的取值范围是10-100",
            }
        }
        with self.assertRaises(pdd_client.PddError) as ctx:
            pdd_client._raise_from_error(payload)
        self.assertIn("pageSize", ctx.exception.hint)
        self.assertNotIn("接口权限不足", ctx.exception.hint)

    def test_generic_50001_still_points_to_permission(self):
        payload = {"error_response": {"error_code": 50001, "error_msg": "接口权限不足"}}
        with self.assertRaises(pdd_client.PddError) as ctx:
            pdd_client._raise_from_error(payload)
        self.assertIn("接口权限不足", ctx.exception.hint)


class AuthorityTest(unittest.TestCase):
    def test_status_reads_bind_flag(self):
        async def fake_call(type_: str, biz: dict):
            self.assertEqual(type_, "pdd.ddk.member.authority.query")
            self.assertIn(biz.get("pid", biz.get("p_id")), (settings.PDD_PID,))
            return {"bind": 1}

        with mock.patch("app.services.pdd_client._call", new=fake_call):
            state = asyncio.run(pdd_client.authority_status())
        self.assertTrue(state["bound"])
        self.assertEqual(state["pid"], settings.PDD_PID)

    def test_authority_url_uses_p_id_list_and_channel_10(self):
        captured: dict = {}

        async def fake_call(type_: str, biz: dict):
            captured["type"] = type_
            captured.update(biz)
            return {"url_list": [{"we_app_web_view_url": "https://example.com/authorize"}]}

        with mock.patch("app.services.pdd_client._call", new=fake_call):
            url = asyncio.run(pdd_client.authority_url("u-123"))
        self.assertEqual(captured["type"], "pdd.ddk.rp.prom.url.generate")
        self.assertEqual(captured["p_id_list"], [settings.PDD_PID])
        self.assertEqual(captured["channel_type"], 10)
        self.assertIn("uid", captured["custom_parameters"])
        self.assertEqual(url, "https://example.com/authorize")


class SearchParamTest(unittest.TestCase):
    def test_page_size_clamped_to_gateway_range(self):
        captured: dict = {}

        async def fake_call(type_: str, biz: dict):
            captured.update(biz)
            return {"goods_list": [], "total_count": 0}

        with mock.patch("app.services.pdd_client._call", new=fake_call):
            asyncio.run(pdd_client.search_goods("保温杯", page_size=5))
        self.assertEqual(captured["page_size"], 10)

    def test_page_size_upper_bound(self):
        captured: dict = {}

        async def fake_call(type_: str, biz: dict):
            captured.update(biz)
            return {"goods_list": [], "total_count": 0}

        with mock.patch("app.services.pdd_client._call", new=fake_call):
            asyncio.run(pdd_client.search_goods("保温杯", page_size=500))
        self.assertEqual(captured["page_size"], 100)


class NormalizeTest(unittest.TestCase):
    RAW = {
        "goods_id": 123456,
        "goods_sign": "abc==",
        "goods_name": "  316 不锈钢保温杯  ",
        "goods_thumbnail_url": "https://img.pddpic.com/a.jpg",
        "min_group_price": 1990,
        "min_normal_price": 3990,
        "coupon_discount": 500,
        "sales_tip": "已拼1万+件",
        "mall_name": "某某旗舰店",
    }

    def test_fields_mapped(self):
        item = pdd_client.normalize_goods(self.RAW)
        self.assertEqual(item["goodsId"], "123456")
        self.assertEqual(item["title"], "316 不锈钢保温杯")
        self.assertEqual(item["price"], 19.9)
        self.assertEqual(item["normalPrice"], 39.9)
        self.assertEqual(item["coupon"], 5.0)
        self.assertEqual(item["sourceUrl"], "https://mobile.yangkeduo.com/goods.html?goods_id=123456")

    def test_missing_price_is_zero_not_original_price(self):
        raw = dict(self.RAW)
        raw.pop("min_group_price")
        item = pdd_client.normalize_goods(raw)
        # 不能拿原价冒充券后价
        self.assertEqual(item["price"], 0.0)

    def test_missing_everything_is_empty(self):
        item = pdd_client.normalize_goods({})
        self.assertEqual(item["title"], "")
        self.assertEqual(item["price"], 0.0)
        self.assertEqual(item["sourceUrl"], "")


if __name__ == "__main__":
    unittest.main()
