"""顾客自助改地址接口单测：归属、状态、格式、副作用。

直接调用路由函数（不经 HTTP），用 SQLite 内存库，不依赖本机 MySQL。
覆盖：本人可改、他人订单 403、缺 clientId 400、已发货/已完成/退款中 409、
必填缺失 400、手机号格式 400、同步地址簿、会话 system 消息、地址快照回写。
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.core import ApiError
from app.api.orders import update_order_address
from app.models import Address, Base, ChatMessage, Order
from app.schemas import OrderAddressIn


class FakeRequest:
    """路由里只用到 request.state.request_id。"""

    class _State:
        request_id = "test-req"

    state = _State()


def make_order(oid: str, client: str, status: str = "已付款", **kw) -> Order:
    return Order(
        id=oid,
        customer=kw.get("customer", "张三"),
        product="316 不锈钢保温杯 500ml",
        product_id="p-002",
        qty=1,
        amount=45.0,
        status=status,
        logistics=kw.get("logistics", ""),
        channel="小程序",
        client_id=client,
        address=json.dumps(
            {"name": "张三", "phone": "13800000000", "region": "浙江省 杭州市", "detail": "旧地址 1 号"},
            ensure_ascii=False,
        ),
        items=json.dumps([{"title": "316 不锈钢保温杯 500ml", "qty": 1, "price": 45.0}], ensure_ascii=False),
        created_at=datetime(2026, 12, 10, 9, 0),
    )


class OrderAddressTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.client = "c-1"
        self.order = make_order("o-abc1234567", self.client)
        self.other = make_order("o-other00001", "c-2")
        self.db.add_all([self.order, self.other])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _call(self, order_id="o-abc1234567", **kw):
        payload = OrderAddressIn(
            clientId=kw.pop("clientId", self.client),
            name=kw.pop("name", "李四"),
            phone=kw.pop("phone", "13900000000"),
            region=kw.pop("region", "上海市 徐汇区"),
            detail=kw.pop("detail", "新地址 8 号"),
            syncToBook=kw.pop("syncToBook", False),
            conversationId=kw.pop("conversationId", ""),
        )
        res = update_order_address(order_id, payload, FakeRequest(), self.db)
        return res["data"]

    # ---------- 成功路径 ----------

    def test_owner_can_update_before_shipping(self):
        data = self._call()
        self.assertEqual(data["address"]["detail"], "新地址 8 号")
        self.assertEqual(data["status"], "已付款")
        self.db.expire_all()
        row = self.db.get(Order, "o-abc1234567")
        self.assertEqual(json.loads(row.address)["name"], "李四")
        self.assertEqual(json.loads(row.address)["phone"], "13900000000")

    def test_pending_payment_also_editable(self):
        self.order.status = "待付款"
        self.db.commit()
        data = self._call()
        self.assertEqual(data["address"]["detail"], "新地址 8 号")

    def test_sync_to_book_creates_address(self):
        data = self._call(syncToBook=True)
        self.assertTrue(data["syncedToBook"])
        rows = self.db.query(Address).filter(Address.client_id == self.client).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].detail, "新地址 8 号")
        self.assertEqual(rows[0].tag, "自助修改")

    def test_sync_to_book_is_idempotent(self):
        self._call(syncToBook=True)
        data = self._call(syncToBook=True)

        self.assertFalse(data["syncedToBook"])
        self.assertEqual(self.db.query(Address).filter(Address.client_id == self.client).count(), 1)

    def test_conversation_gets_system_message(self):
        self._call(conversationId="mp-c-1")
        rows = (
            self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == "mp-c-1", ChatMessage.role == "system")
            .all()
        )
        self.assertEqual(len(rows), 1)
        self.assertIn("修改订单", rows[0].content)
        self.assertIn("新地址 8 号", rows[0].content)

    def test_no_conversation_no_message(self):
        self._call()
        self.assertEqual(self.db.query(ChatMessage).count(), 0)

    # ---------- 归属 ----------

    def test_other_customers_order_forbidden(self):
        with self.assertRaises(ApiError) as ctx:
            self._call(order_id="o-other00001")
        self.assertEqual(ctx.exception.code, 40307)
        self.assertEqual(ctx.exception.status, 403)

    def test_missing_client_id(self):
        with self.assertRaises(ApiError) as ctx:
            self._call(clientId="")
        self.assertEqual(ctx.exception.code, 40040)

    def test_order_without_client_id_is_not_owned(self):
        self.order.client_id = ""
        self.db.commit()
        with self.assertRaises(ApiError) as ctx:
            self._call()
        self.assertEqual(ctx.exception.code, 40307)

    def test_missing_order(self):
        with self.assertRaises(ApiError) as ctx:
            self._call(order_id="o-notexist01")
        self.assertEqual(ctx.exception.code, 40420)

    def test_ownership_checked_before_status(self):
        """别人的已发货订单：报 403 归属错误，不能透露它发没发货。"""
        self.other.status = "已发货"
        self.db.commit()
        with self.assertRaises(ApiError) as ctx:
            self._call(order_id="o-other00001")
        self.assertEqual(ctx.exception.code, 40307)

    # ---------- 状态 ----------

    def test_shipped_locked(self):
        for status in ("已发货", "已完成", "退款中", "已退款"):
            with self.subTest(status=status):
                self.order.status = status
                self.db.commit()
                with self.assertRaises(ApiError) as ctx:
                    self._call()
                self.assertEqual(ctx.exception.code, 40930)
                self.assertEqual(ctx.exception.status, 409)

    def test_status_error_message_names_current_state(self):
        self.order.status = "已发货"
        self.db.commit()
        with self.assertRaises(ApiError) as ctx:
            self._call()
        self.assertIn("已发货", ctx.exception.message)

    # ---------- 格式 ----------

    def test_required_fields(self):
        for field in ("name", "phone", "detail"):
            with self.subTest(field=field):
                with self.assertRaises(ApiError) as ctx:
                    self._call(**{field: "   "})
                self.assertEqual(ctx.exception.code, 40041)

    def test_invalid_phone(self):
        with self.assertRaises(ApiError) as ctx:
            self._call(phone="abc123")
        self.assertEqual(ctx.exception.code, 40044)

    def test_phone_with_spaces_and_dash_ok(self):
        data = self._call(phone="139-0000 0000")
        self.assertEqual(data["address"]["phone"], "139-0000 0000")

    def test_region_optional(self):
        data = self._call(region="")
        self.assertEqual(data["address"]["region"], "")

    # ---------- 截断保护 ----------

    def test_long_text_truncated(self):
        data = self._call(detail="详" * 400)
        self.assertEqual(len(data["address"]["detail"]), 255)


if __name__ == "__main__":
    unittest.main()
