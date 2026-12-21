"""订单归属回归：列表按 clientId 过滤、详情校验归属、手机号核身关联。

这三条是「别人的订单串到自己名下」「客服看不到顾客订单」的根因与修复验证：
1. 列表接口必须同时认 clientId / client_id —— 小程序发 clientId，只声明 client_id 时会被忽略，
   于是返回全库订单（本次线上现象）；
2. 详情接口带 clientId 时校验归属，不能拿单号看别人的单；
3. 手机号核身：换设备/清缓存后订单落在旧 clientId 下，核验后可关联回当前账号。
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.core import ApiError
from app.api.orders import claim_orders, get_order, list_orders
from app.models import Base, ChatConversation, Order
from app.schemas import OrderClaimIn
from app.services import agent_ops, identity


class FakeRequest:
    class _State:
        request_id = "test-req"

    state = _State()


def make_order(oid: str, client: str, phone: str = "13800000000", **kw) -> Order:
    return Order(
        id=oid,
        customer=kw.get("customer", "张三"),
        product=kw.get("product", "316 不锈钢保温杯"),
        product_id=kw.get("product_id", ""),
        qty=1,
        amount=kw.get("amount", 45.0),
        status=kw.get("status", "已付款"),
        logistics="",
        channel=kw.get("channel", "小程序"),
        client_id=client,
        address=json.dumps(
            {"name": "张三", "phone": phone, "region": "浙江省 杭州市", "detail": "1 号"},
            ensure_ascii=False,
        ),
        items=json.dumps(
            [{"title": "316 不锈钢保温杯", "qty": 1, "price": 45.0, "image": "/uploads/a.jpg"}],
            ensure_ascii=False,
        ),
        created_at=datetime(2026, 12, 11, 10, 0),
    )


class PhoneUtilTest(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(identity.extract_mobile("下单手机号 19173440935 你查下"), "19173440935")
        self.assertEqual(identity.extract_mobile("订单 o-1917344093512"), "")

    def test_mask(self):
        self.assertEqual(identity.mask_phone("19173440935"), "191****0935")


class ListFilterTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.mine = make_order("o-mine000001", "c-1")
        self.other = make_order("o-other00001", "c-2")
        self.orphan = make_order("o-orphan0001", "")
        self.db.add_all([self.mine, self.other, self.orphan])
        self.db.commit()

    def _list(self, **kw):
        return list_orders(
            request=FakeRequest(),
            status=None,
            customer=None,
            channel=None,
            clientId=kw.get("clientId", ""),
            client_id=kw.get("client_id", ""),
            page_no=1,
            size=20,
            db=self.db,
        )["data"]

    def test_clientId_is_honored(self):
        """小程序发 clientId：只能看到自己那一单，别人的与无主的都不出现。"""
        data = self._list(clientId="c-1")
        self.assertEqual([o["id"] for o in data["items"]], ["o-mine000001"])
        self.assertEqual(data["total"], 1)

    def test_client_id_compat(self):
        data = self._list(client_id="c-2")
        self.assertEqual([o["id"] for o in data["items"]], ["o-other00001"])

    def test_admin_without_client_sees_all(self):
        self.assertEqual(self._list()["total"], 3)

    def test_image_field_present(self):
        item = self._list(clientId="c-1")["items"][0]
        self.assertEqual(item["image"], "/uploads/a.jpg")


class DetailOwnerTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(make_order("o-mine000001", "c-1"))
        self.db.add(make_order("o-other00001", "c-2"))
        self.db.commit()

    def test_owner_ok(self):
        data = get_order("o-mine000001", FakeRequest(), clientId="c-1", client_id="", db=self.db)["data"]
        self.assertEqual(data["id"], "o-mine000001")

    def test_other_client_forbidden(self):
        with self.assertRaises(ApiError) as ctx:
            get_order("o-other00001", FakeRequest(), clientId="c-1", client_id="", db=self.db)
        self.assertEqual(ctx.exception.code, 40307)


class ClaimTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(make_order("o-old0000001", "c-old", phone="19173440935"))
        self.db.add(make_order("o-old0000002", "c-old", phone="19173440935", status="待付款"))
        self.db.add(make_order("o-stranger01", "c-x", phone="13800138000"))
        self.db.add(make_order("o-orphan0001", "", phone="19173440935"))
        self.db.commit()

    def test_claim_moves_only_matching_phone(self):
        result = identity.claim_orders(self.db, "c-new", "19173440935")
        self.assertEqual(result["matched"], 3)
        self.assertEqual(len(result["claimed"]), 3)
        self.db.commit()
        owners = {o.id: o.client_id for o in self.db.query(Order).all()}
        self.assertEqual(owners["o-old0000001"], "c-new")
        self.assertEqual(owners["o-orphan0001"], "c-new")
        # 别的号码的订单绝不能被顺带认领
        self.assertEqual(owners["o-stranger01"], "c-x")

    def test_claim_twice_is_idempotent(self):
        identity.claim_orders(self.db, "c-new", "19173440935")
        self.db.commit()
        again = identity.claim_orders(self.db, "c-new", "19173440935")
        self.assertEqual(len(again["claimed"]), 0)
        self.assertEqual(len(again["alreadyMine"]), 3)

    def test_no_match_404(self):
        with self.assertRaises(ApiError) as ctx:
            claim_orders(
                OrderClaimIn(clientId="c-new", phone="13900000000"), FakeRequest(), db=self.db
            )
        self.assertEqual(ctx.exception.code, 40421)

    def test_bad_phone_400(self):
        with self.assertRaises(ApiError) as ctx:
            claim_orders(OrderClaimIn(clientId="c-new", phone="123"), FakeRequest(), db=self.db)
        self.assertEqual(ctx.exception.code, 40044)

    def test_claim_returns_orders_with_image(self):
        data = claim_orders(
            OrderClaimIn(clientId="c-new", phone="19173440935"), FakeRequest(), db=self.db
        )["data"]
        self.assertEqual(data["total"], 3)
        self.assertTrue(all(o["image"] == "/uploads/a.jpg" for o in data["orders"]))


class AgentPhoneTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.agent = "小王"
        self.db.add(
            ChatConversation(
                id="conv-1", client_id="c-now", status="human", assignee=self.agent
            )
        )
        self.db.add(make_order("o-old0000001", "c-old", phone="19173440935"))
        self.db.add(make_order("o-now0000001", "c-now", phone="19173440935"))
        self.db.commit()

    def test_guard_requires_owner(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.claim_orders_for_customer(self.db, "conv-1", "别人", "19173440935")
        self.assertEqual(ctx.exception.code, 40306)

    def test_by_phone_marks_owner(self):
        data = agent_ops.orders_by_phone_for_agent(self.db, "conv-1", self.agent, "19173440935")
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["unclaimed"], 1)
        flags = {it["id"]: it["isCurrentCustomer"] for it in data["items"]}
        self.assertTrue(flags["o-now0000001"])
        self.assertFalse(flags["o-old0000001"])

    def test_claim_links_to_current_customer(self):
        result = agent_ops.claim_orders_for_customer(self.db, "conv-1", self.agent, "19173440935")
        self.assertEqual(len(result["claimed"]), 1)
        self.db.commit()
        self.assertEqual(self.db.get(Order, "o-old0000001").client_id, "c-now")
        profile = agent_ops.customer_profile(self.db, "conv-1", self.agent)
        self.assertEqual(profile["stats"]["orderCount"], 2)
        self.assertIn("19173440935", profile["phones"])

    def test_bad_phone_rejected(self):
        with self.assertRaises(agent_ops.AgentOrderError) as ctx:
            agent_ops.orders_by_phone_for_agent(self.db, "conv-1", self.agent, "138")
        self.assertEqual(ctx.exception.code, 40044)


if __name__ == "__main__":
    unittest.main()
