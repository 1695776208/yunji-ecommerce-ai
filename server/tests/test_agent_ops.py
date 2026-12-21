"""坐席订单能力单测：权限、归属、状态限制、副作用（系统消息 / 地址簿）。

用 SQLite 内存库，不依赖本机 MySQL。
"""
from __future__ import annotations

import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Address, Base, ChatMessage, Order
from app.services import agent_ops, conversation as conv


class AgentOpsTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.cid = "mp-client-1"
        self.client = "client-1"
        conv.ensure(self.db, self.cid, self.client)
        conv.handoff(self.db, self.cid, "想改地址")
        conv.claim(self.db, self.cid, "客服A")

        self.order = Order(
            id="o-abc1234567",
            customer="张三",
            product="保温杯",
            product_id="p-1",
            qty=2,
            amount=99.0,
            status="已付款",
            logistics="",
            channel="小程序",
            client_id=self.client,
            address=json.dumps(
                {"name": "张三", "phone": "13800000000", "region": "浙江省 杭州市", "detail": "旧地址 1 号"},
                ensure_ascii=False,
            ),
            items=json.dumps([{"title": "保温杯", "qty": 2, "price": 49.5}], ensure_ascii=False),
        )
        self.other_order = Order(
            id="o-other99999",
            customer="别人",
            product="露营椅",
            status="已付款",
            client_id="client-2",
        )
        self.db.add_all([self.order, self.other_order])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _system_msgs(self):
        return [
            m.content
            for m in self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == self.cid, ChatMessage.role == "system")
            .all()
        ]

    # ---------- 只读档案 ----------

    def test_customer_profile_lists_orders_and_stats(self):
        p = agent_ops.customer_profile(self.db, self.cid, "客服A")
        self.assertEqual(p["clientId"], self.client)
        self.assertEqual(p["name"], "张三")
        self.assertTrue(p["isOwner"])
        self.assertEqual(p["stats"]["orderCount"], 1)
        self.assertEqual(p["stats"]["toShip"], 1)
        self.assertEqual(p["orders"][0]["id"], "o-abc1234567")
        self.assertTrue(p["orders"][0]["canEditAddress"])
        self.assertTrue(p["orders"][0]["canShip"])
        self.assertEqual(p["orders"][0]["address"]["detail"], "旧地址 1 号")

    def test_profile_does_not_leak_other_customers_orders(self):
        p = agent_ops.customer_profile(self.db, self.cid, "客服A")
        self.assertNotIn("o-other99999", [o["id"] for o in p["orders"]])

    # ---------- 顾客资料权限 ----------

    def test_other_agent_cannot_read_profile(self):
        """已被别人接管的会话，其他坐席连档案都看不了，杜绝翻看陌生顾客订单。"""
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.customer_profile(self.db, self.cid, "客服B")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, 40306)

    def test_waiting_profile_view_claims_conversation(self):
        """waiting 状态下查看档案即登记接管，抢到的坐席才能继续看。"""
        cid = "mp-client-3"
        conv.ensure(self.db, cid, self.client)
        conv.handoff(self.db, cid, "想查物流")
        p = agent_ops.customer_profile(self.db, cid, "客服B")
        self.assertTrue(p["isOwner"])
        self.assertEqual(p["status"], "human")
        self.assertEqual(p["assignee"], "客服B")

    def test_ai_mode_profile_forbidden(self):
        cid = "mp-client-4"
        conv.ensure(self.db, cid, self.client)
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.customer_profile(self.db, cid, "客服A")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, 40308)

    def test_closed_profile_forbidden(self):
        conv.close(self.db, self.cid, "客服A")
        with self.assertRaises(agent_ops.AgentOrderError):
            agent_ops.customer_profile(self.db, self.cid, "客服A")

    # ---------- 按单号挂订单进会话 ----------

    def test_attach_order_by_full_id(self):
        r = agent_ops.add_order_to_conversation(self.db, self.cid, "客服A", "o-abc1234567")
        self.assertEqual(r["order"]["id"], "o-abc1234567")

    def test_attach_order_by_suffix(self):
        r = agent_ops.add_order_to_conversation(self.db, self.cid, "客服A", "1234567")
        self.assertEqual(r["order"]["id"], "o-abc1234567")

    def test_attach_ambiguous_suffix_rejected(self):
        """后几位同时命中两笔时不能随便挑一单发给顾客，明确要求补全。"""
        self.db.add(
            Order(
                id="o-xyz1234567",
                customer="张三",
                product="露营椅",
                status="已付款",
                client_id=self.client,
            )
        )
        self.db.commit()
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.add_order_to_conversation(self.db, self.cid, "客服A", "1234567")
        self.assertEqual(ctx.exception.code, 40042)

    def test_attach_other_customers_order_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.add_order_to_conversation(self.db, self.cid, "客服A", "o-other99999")
        self.assertEqual(ctx.exception.code, 40307)

    def test_attach_requires_ownership(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.add_order_to_conversation(self.db, self.cid, "客服B", "o-abc1234567")
        self.assertEqual(ctx.exception.status, 403)

    def test_attach_unknown_order_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.add_order_to_conversation(self.db, self.cid, "客服A", "o-notexist99")
        self.assertEqual(ctx.exception.code, 40307)

    # ---------- 改地址 ----------

    def test_update_address_success_writes_system_message(self):
        r = agent_ops.update_order_address(
            self.db, self.cid, "客服A", "o-abc1234567",
            "李四", "13900000000", "上海市 徐汇区", "新地址 8 号",
        )
        self.assertEqual(r["address"]["detail"], "新地址 8 号")
        self.db.refresh(self.order)
        self.assertEqual(json.loads(self.order.address)["name"], "李四")
        self.assertTrue(any("修改订单" in m for m in self._system_msgs()))

    def test_update_address_syncs_to_address_book(self):
        agent_ops.update_order_address(
            self.db, self.cid, "客服A", "o-abc1234567",
            "李四", "13900000000", "上海市 徐汇区", "新地址 8 号",
            sync_to_book=True,
        )
        self.db.commit()
        rows = self.db.query(Address).filter(Address.client_id == self.client).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].detail, "新地址 8 号")

    def test_other_agent_cannot_update(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.update_order_address(
                self.db, self.cid, "客服B", "o-abc1234567",
                "李四", "13900000000", "", "新地址",
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_not_claimed_cannot_update(self):
        cid = "mp-client-2"
        conv.ensure(self.db, cid, self.client)
        conv.handoff(self.db, cid)
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.update_order_address(
                self.db, cid, "客服A", "o-abc1234567", "李四", "13900000000", "", "新地址"
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_cannot_touch_other_customers_order(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.update_order_address(
                self.db, self.cid, "客服A", "o-other99999",
                "李四", "13900000000", "", "新地址",
            )
        self.assertEqual(ctx.exception.status, 403)

    def test_shipped_order_address_locked(self):
        self.order.status = "已发货"
        self.db.commit()
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.update_order_address(
                self.db, self.cid, "客服A", "o-abc1234567",
                "李四", "13900000000", "", "新地址",
            )
        self.assertEqual(ctx.exception.status, 409)

    def test_invalid_phone_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.update_order_address(
                self.db, self.cid, "客服A", "o-abc1234567", "李四", "abc", "", "新地址"
            )
        self.assertEqual(ctx.exception.status, 400)

    def test_empty_detail_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError):
            agent_ops.update_order_address(
                self.db, self.cid, "客服A", "o-abc1234567", "李四", "13900000000", "", "  "
            )

    # ---------- 代发货 ----------

    def test_ship_order_sets_logistics_and_notifies(self):
        r = agent_ops.ship_order(self.db, self.cid, "客服A", "o-abc1234567", "顺丰 SF123")
        self.assertEqual(r["order"]["status"], "已发货")
        self.assertEqual(r["order"]["logistics"], "顺丰 SF123")
        self.assertTrue(any("物流单号" in m for m in self._system_msgs()))

    def test_ship_generates_logistics_when_blank(self):
        r = agent_ops.ship_order(self.db, self.cid, "客服A", "o-abc1234567", "")
        self.assertTrue(r["order"]["logistics"])

    def test_cannot_ship_unpaid_order(self):
        self.order.status = "待付款"
        self.db.commit()
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.ship_order(self.db, self.cid, "客服A", "o-abc1234567", "")
        self.assertEqual(ctx.exception.status, 409)

    def test_shipped_order_cannot_ship_twice(self):
        agent_ops.ship_order(self.db, self.cid, "客服A", "o-abc1234567", "SF1")
        with self.assertRaises(agent_ops.AgentOrderError):
            agent_ops.ship_order(self.db, self.cid, "客服A", "o-abc1234567", "SF2")

    # ---------- 备注 ----------

    def test_remark_is_silent(self):
        before = len(self._system_msgs())
        r = agent_ops.set_order_remark(self.db, self.cid, "客服A", "o-abc1234567", "客户要求周末送")
        self.assertEqual(r["order"]["remark"], "客户要求周末送")
        self.assertEqual(len(self._system_msgs()), before)

    def test_remark_requires_ownership(self):
        with self.assertRaises(agent_ops.AgentOrderError):
            agent_ops.set_order_remark(self.db, self.cid, "客服B", "o-abc1234567", "越权备注")


if __name__ == "__main__":
    unittest.main()


class LookupOrderTest(unittest.TestCase):
    """坐席按单号反查归属：解释「顾客说的这单为什么不在他的列表里」。"""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.cid = "mp-c1"
        conv.ensure(self.db, self.cid, "client-1")
        conv.handoff(self.db, self.cid)
        conv.claim(self.db, self.cid, "客服A")
        self.db.add(Order(id="o-mine000001", customer="张三", product="保温杯", status="待付款", client_id="client-1"))
        self.db.add(Order(id="o-theirs0001", customer="李四", product="露营椅", status="待付款", client_id="client-2"))
        self.db.add(Order(id="o-nobody0001", customer="王五", product="音箱", status="已完成", client_id=""))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_own_order(self):
        r = agent_ops.lookup_order_for_agent(self.db, self.cid, "客服A", "o-mine000001")
        self.assertTrue(r["found"])
        self.assertTrue(r["isCurrentCustomer"])
        self.assertIn("当前顾客", r["reason"])

    def test_other_account_order_explains_mismatch(self):
        r = agent_ops.lookup_order_for_agent(self.db, self.cid, "客服A", "o-theirs0001")
        self.assertTrue(r["found"])
        self.assertFalse(r["isCurrentCustomer"])
        self.assertEqual(r["ownerClientId"], "client-2")
        self.assertIn("另一个账号", r["reason"])

    def test_unbound_order(self):
        r = agent_ops.lookup_order_for_agent(self.db, self.cid, "客服A", "o-nobody0001")
        self.assertTrue(r["found"])
        self.assertIn("没有绑定账号", r["reason"])

    def test_unknown_order(self):
        r = agent_ops.lookup_order_for_agent(self.db, self.cid, "客服A", "o-notexist99")
        self.assertFalse(r["found"])
        self.assertIn("没有这个订单号", r["reason"])

    def test_requires_owner(self):
        with self.assertRaises(agent_ops.AgentOrderError):
            agent_ops.lookup_order_for_agent(self.db, self.cid, "客服B", "o-mine000001")


class AgentRefundTest(unittest.TestCase):
    """客服代退款：两步状态机（退款中 → 已退款），权限与状态白名单都在服务端。"""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.cid = "mp-refund-1"
        self.client = "client-r1"
        conv.ensure(self.db, self.cid, self.client)
        conv.handoff(self.db, self.cid, "要退款")
        conv.claim(self.db, self.cid, "客服A")
        self.db.add_all(
            [
                Order(id="o-pay0000001", product="保温杯", amount=99.0, status="已付款", client_id=self.client),
                Order(id="o-ship000001", product="保温杯", amount=99.0, status="已发货", client_id=self.client),
                Order(id="o-wait000001", product="保温杯", amount=99.0, status="待付款", client_id=self.client),
                Order(id="o-done000001", product="保温杯", amount=99.0, status="已完成", client_id=self.client),
                Order(id="o-foreign001", product="保温杯", amount=99.0, status="已付款", client_id="client-other"),
            ]
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _msgs(self):
        return [
            m.content
            for m in self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == self.cid, ChatMessage.role == "system")
            .all()
        ]

    def test_flags_in_order_out(self):
        p = agent_ops.customer_profile(self.db, self.cid, "客服A")
        by_id = {o["id"]: o for o in p["orders"]}
        self.assertTrue(by_id["o-pay0000001"]["canRefund"])
        self.assertTrue(by_id["o-ship000001"]["canRefund"])
        self.assertFalse(by_id["o-wait000001"]["canRefund"])
        self.assertFalse(by_id["o-done000001"]["canRefund"])
        self.assertEqual(by_id["o-pay0000001"]["refundState"], "")

    def test_two_step_refund(self):
        r = agent_ops.refund_order(self.db, self.cid, "客服A", "o-ship000001", "尺寸/规格不合适")
        self.assertEqual(r["order"]["status"], "退款中")
        self.assertEqual(r["order"]["refundReason"], "尺寸/规格不合适")
        self.assertTrue(r["order"]["canConfirmRefund"])
        self.assertTrue(any("退款" in m and "尺寸/规格不合适" in m for m in self._msgs()))

        r = agent_ops.refund_order(self.db, self.cid, "客服A", "o-ship000001")
        self.assertEqual(r["order"]["status"], "已退款")
        self.assertFalse(r["order"]["canConfirmRefund"])
        self.assertTrue(any("已退款完成" in m for m in self._msgs()))

    def test_unpaid_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.refund_order(self.db, self.cid, "客服A", "o-wait000001")
        self.assertEqual(ctx.exception.code, 40933)

    def test_completed_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.refund_order(self.db, self.cid, "客服A", "o-done000001")
        self.assertEqual(ctx.exception.code, 40934)

    def test_double_refund_rejected(self):
        agent_ops.refund_order(self.db, self.cid, "客服A", "o-pay0000001")
        agent_ops.refund_order(self.db, self.cid, "客服A", "o-pay0000001")
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.refund_order(self.db, self.cid, "客服A", "o-pay0000001")
        self.assertEqual(ctx.exception.code, 40932)

    def test_foreign_order_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.refund_order(self.db, self.cid, "客服A", "o-foreign001")
        self.assertEqual(ctx.exception.code, 40307)

    def test_non_owner_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.refund_order(self.db, self.cid, "客服B", "o-pay0000001")
        self.assertEqual(ctx.exception.code, 40306)


class AgentCustomerInfoTest(unittest.TestCase):
    """代顾客维护地址簿 / 写顾客备注。"""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.cid = "mp-info-1"
        self.client = "client-i1"
        conv.ensure(self.db, self.cid, self.client)
        conv.handoff(self.db, self.cid, "改地址")
        conv.claim(self.db, self.cid, "客服A")
        self.db.add(
            Address(id="a-old", client_id=self.client, name="张三", phone="13800000000", region="浙江省", detail="旧")
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_add_and_update_address(self):
        r = agent_ops.save_customer_address(
            self.db,
            self.cid,
            "客服A",
            {"name": "李四", "phone": "13900000000", "region": "江苏省 南京市", "detail": "新址 2 号"},
        )
        self.assertEqual(r["action"], "新增")
        self.assertEqual(r["address"]["tag"], "客服代录")

        r2 = agent_ops.save_customer_address(
            self.db,
            self.cid,
            "客服A",
            {"id": r["address"]["id"], "name": "李四", "phone": "13900000001", "region": "江苏省 南京市", "detail": "新址 3 号", "setDefault": True},
        )
        self.assertEqual(r2["action"], "修改")
        self.assertEqual(r2["address"]["detail"], "新址 3 号")
        self.assertTrue(r2["address"]["isDefault"])

        p = agent_ops.customer_profile(self.db, self.cid, "客服A")
        defaults = [a for a in p["addresses"] if a["isDefault"]]
        self.assertEqual(len(defaults), 1)

    def test_blank_fields_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.save_customer_address(self.db, self.cid, "客服A", {"name": "", "phone": "", "detail": ""})
        self.assertEqual(ctx.exception.code, 40040)

    def test_foreign_address_rejected(self):
        self.db.add(Address(id="a-foreign", client_id="client-other", name="别人", phone="13700000000", detail="x"))
        self.db.commit()
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.save_customer_address(
                self.db,
                self.cid,
                "客服A",
                {"id": "a-foreign", "name": "别人", "phone": "13700000000", "detail": "x"},
            )
        self.assertEqual(ctx.exception.code, 40440)

    def test_customer_note(self):
        r = agent_ops.set_customer_note(self.db, self.cid, "客服A", "放门口")
        self.assertEqual(r["customerNote"], "放门口")
        p = agent_ops.customer_profile(self.db, self.cid, "客服A")
        self.assertEqual(p["customerNote"], "放门口")
