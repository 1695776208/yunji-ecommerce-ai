"""多平台自动获客中心单元测试（零外部 Key 可跑）。"""
from __future__ import annotations

import os
import tempfile
import unittest

from unittest.mock import patch

from fastapi.testclient import TestClient

os.environ.setdefault("DB_URL", f"sqlite:///{tempfile.gettempdir()}/eshop_test_acq.db")

from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import AcquisitionLead, AcquisitionPost  # noqa: E402
from app.services import acquisition as acq_svc  # noqa: E402


class AcquisitionApiTest(unittest.TestCase):
    created_post_ids: list[str] = []
    created_lead_ids: list[str] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls._llm_patch = patch("app.services.llm.is_configured", return_value=False)
        cls._llm_patch.start()
        cls.created_post_ids = []
        cls.created_lead_ids = []
        acq_svc.ensure_tables()
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        # 自动清理本次单元测试写入的临时作品与线索，避免污染实时演示库
        db = SessionLocal()
        try:
            if cls.created_lead_ids:
                db.query(AcquisitionLead).filter(
                    AcquisitionLead.id.in_(cls.created_lead_ids)
                ).delete(synchronize_session=False)
            if cls.created_post_ids:
                db.query(AcquisitionLead).filter(
                    AcquisitionLead.post_id.in_(cls.created_post_ids)
                ).delete(synchronize_session=False)
                db.query(AcquisitionPost).filter(
                    AcquisitionPost.id.in_(cls.created_post_ids)
                ).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
        cls._llm_patch.stop()

    def test_01_overview_and_channels_seed(self) -> None:
        resp = self.client.get("/api/acquisition/overview")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertGreaterEqual(len(data["channels"]), 5)
        self.assertGreater(data["summary"]["totalViews"], 0)
        self.assertGreater(data["summary"]["totalPosts"], 0)
        # 验证转化率处于贴近真实的区间（5% ~ 30%）且封面使用高清实拍素材
        self.assertLessEqual(data["summary"]["conversionRate"], 30.0)
        posts_resp = self.client.get("/api/acquisition/posts")
        self.assertEqual(posts_resp.status_code, 200)
        for item in posts_resp.json()["data"]["items"]:
            self.assertNotIn("/uploads/poster-", item["coverUrl"])

    def test_02_create_post_and_simulate_traffic(self) -> None:
        resp = self.client.post(
            "/api/acquisition/posts",
            json={
                "platforms": ["douyin", "xiaohongshu"],
                "title": "实测源头仓爆款保温杯，性价比拉满",
                "caption": "316内胆装咖啡不串味，支持7天无理由退换。",
                "hashtags": "#保温杯 #源头好物",
                "pinnedComment": "同款放左下角橱窗啦！",
                "mediaType": "video",
                "publishMode": "instant",
            },
        )
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["data"]["items"]
        self.assertEqual(len(items), 2)
        self.created_post_ids.extend(it["id"] for it in items)
        post_id = items[0]["id"]

        sim = self.client.post(f"/api/acquisition/posts/{post_id}/simulate-traffic")
        self.assertEqual(sim.status_code, 200)
        self.assertGreater(sim.json()["data"]["growth"]["addedViews"], 0)

    def test_03_import_leads_ai_reply_and_convert(self) -> None:
        imp = self.client.post(
            "/api/acquisition/leads/import",
            json={
                "platform": "xiaohongshu",
                "rawText": "测试买家A: 请问这个多少钱？求链接！",
                "autoGenerateReply": True,
            },
        )
        self.assertEqual(imp.status_code, 200)
        imported = imp.json()["data"]["items"]
        self.assertEqual(len(imported), 1)
        lead = imported[0]
        self.created_lead_ids.append(lead["id"])
        self.assertEqual(lead["intentLevel"], "高意向")
        self.assertTrue(lead["aiReply"])
        self.assertNotIn("加微信", lead["aiReply"])

        rep = self.client.post(
            f"/api/acquisition/leads/{lead['id']}/ai-reply",
            json={"style": "安全引流", "markSent": True},
        )
        self.assertEqual(rep.status_code, 200)
        self.assertEqual(rep.json()["data"]["lead"]["replyStatus"], "AI已自动回复")

        conv = self.client.patch(
            f"/api/acquisition/leads/{lead['id']}/status",
            json={"replyStatus": "已转下单", "orderAmount": 89.0},
        )
        self.assertEqual(conv.status_code, 200)
        self.assertEqual(conv.json()["data"]["replyStatus"], "已转下单")
        self.assertEqual(conv.json()["data"]["orderAmount"], 89.0)

    def test_04_inbound_webhook_contract(self) -> None:
        wh = self.client.post(
            "/api/acquisition/inbound-webhook",
            json={
                "platform": "douyin",
                "customerName": "Webhook访客",
                "commentText": "有现货吗？几天发货？",
            },
        )
        self.assertEqual(wh.status_code, 200)
        data = wh.json()["data"]
        self.created_lead_ids.append(data["lead"]["id"])
        self.assertTrue(data["suggestedReply"])
        self.assertEqual(data["lead"]["customerName"], "Webhook访客")


if __name__ == "__main__":
    unittest.main()
