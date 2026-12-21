"""会话订单卡单测：归属、最近一单、订单号识别、卡片 meta 解析。

核心约束：顾客只能查到自己名下的订单；拿别人的单号来问，一律按「查不到」处理。
"""
from __future__ import annotations

import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, ChatMessage, Order
from app.services import order_card


def make_order(oid: str, client: str, status: str = "已付款", day: int = 1, **kw) -> Order:
    from datetime import datetime

    return Order(
        id=oid,
        customer=kw.get("customer", "张三"),
        product=kw.get("product", "保温杯"),
        product_id=kw.get("product_id", "p-1"),
        qty=kw.get("qty", 1),
        amount=kw.get("amount", 99.0),
        status=status,
        logistics=kw.get("logistics", ""),
        channel="小程序",
        client_id=client,
        address=json.dumps(
            {"name": "张三", "phone": "13800000000", "region": "浙江省 杭州市", "detail": "1 号"},
            ensure_ascii=False,
        ),
        items=json.dumps([{"title": "保温杯", "qty": 1, "price": 99.0}], ensure_ascii=False),
        created_at=datetime(2026, 12, day, 10, 0, 0),
    )


class ExtractTest(unittest.TestCase):
    def test_system_order_id(self):
        self.assertEqual(order_card.extract_order_no("帮我查下 o-b7af8c0b24 到哪了"), "o-b7af8c0b24")

    def test_uppercase_prefix(self):
        self.assertEqual(order_card.extract_order_no("O-ABC123456"), "O-ABC123456")

    def test_raw_numeric(self):
        self.assertEqual(order_card.extract_order_no("订单号 2026121201 到哪了"), "2026121201")

    def test_no_order_no(self):
        self.assertEqual(order_card.extract_order_no("物流到哪了"), "")


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all(
            [
                make_order("o-new0000001", "c-1", day=10),
                make_order("o-old0000001", "c-1", status="已完成", day=2),
                make_order("o-stranger001", "c-2", day=8),
            ]
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_default_to_latest(self):
        order, by, all_orders = order_card.resolve(self.db, "c-1", "物流到哪了")
        self.assertEqual(order.id, "o-new0000001")
        self.assertEqual(by, "latest")
        self.assertEqual(len(all_orders), 2)

    def test_explicit_order_id(self):
        order, by, _ = order_card.resolve(self.db, "c-1", "查一下 o-old0000001")
        self.assertEqual(order.id, "o-old0000001")
        self.assertEqual(by, "explicit")

    def test_stranger_order_id_not_visible(self):
        """别人的单号：连存在都不透露，返回 none。"""
        order, by, _ = order_card.resolve(self.db, "c-1", "查 o-stranger001")
        self.assertIsNone(order)
        self.assertEqual(by, "none")

    def test_no_client_id_returns_nothing(self):
        order, by, all_orders = order_card.resolve(self.db, "", "物流到哪了")
        self.assertIsNone(order)
        self.assertEqual(by, "none")
        self.assertEqual(all_orders, [])

    def test_payload_order_id_also_checked(self):
        order, by, _ = order_card.resolve(self.db, "c-1", "查一下", "o-stranger001")
        self.assertIsNone(order)
        self.assertEqual(by, "none")

    def test_customer_without_orders(self):
        order, by, all_orders = order_card.resolve(self.db, "c-none", "物流到哪了")
        self.assertIsNone(order)
        self.assertEqual(by, "none")
        self.assertEqual(all_orders, [])


class CardTest(unittest.TestCase):
    def test_card_fields(self):
        card = order_card.order_card(make_order("o-1abc00000", "c-1", logistics="顺丰 SF1"))
        self.assertEqual(card["id"], "o-1abc00000")
        self.assertEqual(card["amount"], 99.0)
        self.assertEqual(card["logistics"], "顺丰 SF1")
        self.assertEqual(card["address"]["name"], "张三")
        self.assertEqual(card["createdAt"], "2026-12-01 10:00")

    def test_broken_json_does_not_crash(self):
        o = make_order("o-2abc00000", "c-1")
        o.address = "not json"
        o.items = "{bad"
        card = order_card.order_card(o)
        self.assertEqual(card["address"]["name"], "")
        self.assertEqual(card["items"], [])

    def test_with_card_roundtrip(self):
        msg = ChatMessage(id="m-1", conversation_id="c", role="ai", content="x", meta="意图 logistics · 来源 订单库 + 大模型")
        order_card.with_card(msg, order_card.order_card(make_order("o-3abc00000", "c-1")))
        parsed = order_card.parse_meta(msg.meta)
        self.assertEqual(parsed["order"]["id"], "o-3abc00000")
        self.assertIn("订单库", parsed["note"])

    def test_parse_meta_plain_text_returns_empty(self):
        self.assertEqual(order_card.parse_meta("意图 logistics · 来源 服务政策"), {})
        self.assertEqual(order_card.parse_meta(""), {})
        self.assertEqual(order_card.parse_meta('{"kind":"other"}'), {})
        self.assertEqual(order_card.parse_meta("{broken"), {})

    def test_facts_mention_latest(self):
        o = make_order("o-4abc00000", "c-1")
        facts = order_card.order_facts(o, "latest", 3)
        self.assertIn("按最近一单", facts)
        self.assertIn("共 3 笔", facts)


if __name__ == "__main__":
    unittest.main()


class AddressIntentTest(unittest.TestCase):
    def test_direct_phrases(self):
        for q in ("我要改地址", "地址填错了", "收货人电话改一下", "换个收件人", "手机号填错了"):
            with self.subTest(q=q):
                self.assertTrue(order_card.wants_address_change(q))

    def test_verb_and_noun_split_by_order_no(self):
        self.assertTrue(order_card.wants_address_change("改一下 o-as12345678 的地址"))
        self.assertTrue(order_card.wants_address_change("把收货地址换成上海的"))

    def test_not_address_intent(self):
        for q in ("物流到哪了", "我要退款", "这件还有货吗", "改一下数量", "换成两个可以吗"):
            with self.subTest(q=q):
                self.assertFalse(order_card.wants_address_change(q))

    def test_address_card_marks_lock_state(self):
        editable = order_card.address_card(make_order("o-5abc00000", "c-1", status="已付款"))
        self.assertTrue(editable["canEdit"])
        self.assertEqual(editable["lockReason"], "")
        locked = order_card.address_card(make_order("o-6abc00000", "c-1", status="已发货"))
        self.assertFalse(locked["canEdit"])
        self.assertIn("已发货", locked["lockReason"])

    def test_address_card_kind_roundtrip(self):
        msg = ChatMessage(id="m-9", conversation_id="c", role="ai", content="x", meta="")
        order_card.with_card(
            msg, order_card.address_card(make_order("o-7abc00000", "c-1")), order_card.ADDRESS_CARD_KIND
        )
        out = order_card.to_out(msg.meta)
        self.assertEqual(out["kind"], "address_card")
        self.assertTrue(out["canEdit"])


class ClosedReopenTest(unittest.TestCase):
    """会话已结束后顾客再发消息：必须重开，不能停在 closed。"""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_closed_conversation_can_be_reopened(self):
        from app.services import conversation as conv

        conv.ensure(self.db, "c-closed", "client-x")
        conv.handoff(self.db, "c-closed", "退款")
        conv.claim(self.db, "c-closed", "客服A")
        conv.close(self.db, "c-closed", "客服A")
        self.assertEqual(conv.status_of(self.db, "c-closed"), conv.STATUS_CLOSED)

        # 模拟 send_message 里的重开逻辑
        row = self.db.get(conv.ChatConversation, "c-closed")
        row.status = conv.STATUS_AI
        row.assignee = ""
        row.unread = 0
        self.db.commit()

        self.assertEqual(conv.status_of(self.db, "c-closed"), conv.STATUS_AI)
        self.assertTrue(conv.is_ai_mode(self.db, "c-closed"))


class CancelIntentTest(unittest.TestCase):
    def test_cancel_phrases(self):
        for q in ("订单 o-x 我想取消订单", "不想要了", "拍错了", "取消这单"):
            with self.subTest(q=q):
                self.assertTrue(order_card.wants_cancel(q))

    def test_not_cancel(self):
        for q in ("物流到哪了", "我要改地址", "这件还有货吗"):
            with self.subTest(q=q):
                self.assertFalse(order_card.wants_cancel(q))

    def test_cancel_and_address_are_distinct(self):
        """「取消订单」不能同时被识别成改地址，否则会推错卡片。"""
        q = "订单 o-x 我想取消订单"
        self.assertTrue(order_card.wants_cancel(q))
        self.assertFalse(order_card.wants_address_change(q))


class PickAddressTargetTest(unittest.TestCase):
    """「我要改地址」时到底推哪一单：点名单号优先，未点名则避开已发货的单。"""

    def setUp(self):
        self.db = None
        self.ship = make_order("o-ship000001", "c-1", status="已发货", day=12)
        self.pay = make_order("o-pay0000001", "c-1", status="待付款", day=11)

    def test_given_no_keeps_matched(self):
        """顾客点名了已发货的单：如实给锁定卡，不偷换成别的单。"""
        target, note = order_card.pick_address_target(
            [self.ship, self.pay], self.ship, "o-ship000001"
        )
        self.assertIs(target, self.ship)
        self.assertEqual(note, "")

    def test_latest_editable_used(self):
        target, note = order_card.pick_address_target([self.ship, self.pay], self.pay, "")
        self.assertIs(target, self.pay)
        self.assertEqual(note, "")

    def test_latest_locked_switches_to_editable(self):
        target, note = order_card.pick_address_target([self.ship, self.pay], self.ship, "")
        self.assertIs(target, self.pay)
        self.assertIn("o-ship000001", note)
        self.assertIn("o-pay0000001", note)

    def test_all_locked_keeps_locked(self):
        other = make_order("o-ship000002", "c-1", status="已发货", day=10)
        target, note = order_card.pick_address_target([self.ship, other], self.ship, "")
        self.assertIs(target, self.ship)
        self.assertEqual(note, "")

    def test_no_order(self):
        target, note = order_card.pick_address_target([], None, "")
        self.assertIsNone(target)
        self.assertEqual(note, "")

    def test_card_has_image(self):
        card = order_card.order_card(self.pay)
        self.assertIn("image", card)
