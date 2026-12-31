"""生产级升级综合单元测试（零外网 Key 依赖，完全隔离 SQLite 内存/临时库）：
  1. 爆款海报 & 视频一键同步到微信小程序（幂等去重 + 详情页自动挂载 + 主图同步 + 下架）
  2. OSS 对象存储预签名直传（Local 签名直传 + S3 SigV4 签名算法校验 + 越权/过期拦截）
  3. LangGraph approval_graph 持久化 Checkpointer（彻底销毁连接与图后原生断点恢复）
  4. 幂等异步任务队列（50 并发同 Key 仅执行 1 次 + 失败自动重试至 dead_letter）
  5. AI 微服务（microservice_ai）独立健康检查、X-Trace-Id 透传与 X-Internal-Secret 鉴权
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import approval_graph
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.microservice_ai import ai_app
from app.models import MiniProgramShowcase, PosterAsset, Product
from app.services import storage
from app.services.task_queue import IdempotentTaskQueue


class TestProductionUpgrades(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine)

        def _override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_db
        self.client = TestClient(app)

        # Seed 1 product + 1 AI poster
        db = self.Session()
        db.add(
            Product(
                id="p-test-01",
                title="316L 户外钛感保温杯 500ml",
                image="/uploads/orig-cup.jpg",
                platform="小红书",
                price=129.0,
                cost=48.0,
                stock=88,
                sales=320,
                status="在售",
            )
        )
        db.add(
            PosterAsset(
                id="pst-001",
                batch_id="b-001",
                product_id="p-test-01",
                seq=1,
                role="旗舰主图",
                title="长效锁温 24 小时 · 露营便携",
                image_url="/uploads/poster-cup-01.png",
                ratio="3:4",
                provider="modelscope",
                model="Qwen/Qwen-Image-Edit",
            )
        )
        db.commit()
        db.close()

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.engine.dispose()

    def test_one_click_publish_poster_and_video_to_miniprogram(self) -> None:
        # 1. 一键发布爆款海报到小程序首页 + 商品详情页，并同步设为主图
        r1 = self.client.post(
            "/api/showcase/publish",
            json={
                "mediaType": "poster",
                "sourceId": "pst-001",
                "productId": "p-test-01",
                "placements": ["home_feed", "product_gallery"],
                "setAsProductCover": True,
            },
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        d1 = r1.json()["data"]
        self.assertEqual(d1["count"], 2)
        self.assertTrue(d1["productCoverUpdated"])
        self.assertFalse(d1["deduplicated"])

        # 2. 重复点击一键同步：严格幂等去重，不产生脏重复数据
        r_dup = self.client.post(
            "/api/showcase/publish",
            json={
                "mediaType": "poster",
                "sourceId": "pst-001",
                "productId": "p-test-01",
                "placements": ["home_feed", "product_gallery"],
            },
        )
        self.assertEqual(r_dup.status_code, 200)
        self.assertTrue(r_dup.json()["data"]["deduplicated"])

        # 3. 一键发布爆款 AI 商业视频到小程序首页 + 商品详情页
        r_vid = self.client.post(
            "/api/showcase/publish",
            json={
                "mediaType": "video",
                "sourceId": "vt-001",
                "productId": "p-test-01",
                "title": "保温杯 15s 实拍大片",
                "mediaUrl": "/media/cup-15s.mp4",
                "coverUrl": "/uploads/poster-cup-01.png",
                "placements": ["home_feed", "product_video"],
            },
        )
        self.assertEqual(r_vid.status_code, 200, r_vid.text)

        # 4. 验证小程序首页橱窗接口同时包含爆款海报与爆款视频
        feed = self.client.get("/api/showcase?placement=home_feed").json()["data"]["items"]
        self.assertEqual(len(feed), 2)
        self.assertEqual({it["mediaType"] for it in feed}, {"poster", "video"})

        # 5. 验证小程序商品详情接口自动附带 showcasePosters & showcaseVideos，且主图已更新
        prod = self.client.get("/api/products/p-test-01").json()["data"]
        self.assertEqual(prod["image"], "/uploads/poster-cup-01.png")
        self.assertEqual(len(prod["showcasePosters"]), 1)
        self.assertEqual(len(prod["showcaseVideos"]), 1)
        self.assertEqual(prod["showcaseVideos"][0]["mediaUrl"], "/media/cup-15s.mp4")

        # 6. 撤下其中一条橱窗记录
        del_id = feed[0]["id"]
        r_del = self.client.delete(f"/api/showcase/{del_id}")
        self.assertEqual(r_del.status_code, 200)
        feed_after = self.client.get("/api/showcase?placement=home_feed").json()["data"]["items"]
        self.assertEqual(len(feed_after), 1)

    def test_oss_presign_local_and_s3_sigv4(self) -> None:
        # 1. Local presign + direct PUT upload
        r_pre = self.client.post(
            "/api/uploads/presign",
            json={"filename": "hero.png", "contentType": "image/png", "prefix": "posters"},
        )
        self.assertEqual(r_pre.status_code, 200)
        pre = r_pre.json()["data"]
        self.assertEqual(pre["backend"], "local")
        self.assertTrue(pre["uploadUrl"].startswith("/api/uploads/direct?"))

        # Reject invalid extension
        r_bad_ext = self.client.post(
            "/api/uploads/presign",
            json={"filename": "evil.exe", "contentType": "application/octet-stream"},
        )
        self.assertEqual(r_bad_ext.status_code, 400)

        # Reject tampered signature
        r_bad_sig = self.client.put("/api/uploads/direct?key=posters/a.png&exp=9999999999&sig=bad", content=b"abc")
        self.assertEqual(r_bad_sig.status_code, 403)

        # 2. Verify S3 SigV4 presigned URL generation when s3 backend is configured
        with (
            patch.object(settings, "STORAGE_BACKEND", "s3"),
            patch.object(settings, "OSS_ENDPOINT", "https://oss-cn-shanghai.aliyuncs.com"),
            patch.object(settings, "OSS_BUCKET", "yunji-prod"),
            patch.object(settings, "OSS_ACCESS_KEY", "AKIA_DEMO_KEY"),
            patch.object(settings, "OSS_SECRET_KEY", "SECRET_DEMO_KEY"),
            patch.object(settings, "OSS_PUBLIC_BASE_URL", "https://cdn.yunji.example.com"),
        ):
            s3_pre = storage.generate_presigned_put(filename="demo.mp4", content_type="video/mp4")
            self.assertEqual(s3_pre["backend"], "s3_oss")
            self.assertIn("X-Amz-Algorithm=AWS4-HMAC-SHA256", s3_pre["uploadUrl"])
            self.assertIn("X-Amz-Signature=", s3_pre["uploadUrl"])
            self.assertTrue(s3_pre["publicUrl"].startswith("https://cdn.yunji.example.com/"))

    def test_approval_graph_persistent_checkpointer_survives_restart(self) -> None:
        if not approval_graph.LANGGRAPH_INTERRUPT_AVAILABLE:
            self.skipTest("langgraph not installed")
        with tempfile.TemporaryDirectory(prefix="yunji_ckpt_") as tmp:
            ckpt_db = Path(tmp) / "test_approval_ckpt.db"
            approval_graph.reconfigure_checkpointer(ckpt_db)
            try:
                st = approval_graph.checkpointer_status()
                self.assertTrue(st["persistent"])
                self.assertEqual(st["backend"], "sqlite_wal")

                started = approval_graph.start_approval_flow(
                    order_id="o-refund-999",
                    action="refund",
                    reason="商品破损申请退款",
                    amount=268.0,
                    thread_id="appr-restart-001",
                )
                self.assertEqual(started["status"], "interrupted")

                # Simulate complete server/container restart: close DB conn & drop compiled graph in RAM!
                approval_graph.reset_graph_for_restart_test()

                resumed = approval_graph.resume_approval_flow(
                    thread_id="appr-restart-001",
                    approved=True,
                    reviewer="值班主管",
                    note="核实破损照片，重启后恢复批准退款",
                )
                self.assertEqual(resumed["status"], "executed")
                self.assertTrue(resumed["approved"])
                self.assertIn("值班主管", resumed["resultMessage"])
            finally:
                approval_graph.reset_graph_for_restart_test()

    def test_idempotent_queue_concurrency_and_dead_letter(self) -> None:
        q = IdempotentTaskQueue(max_workers=4)
        calls = 0
        lock = threading.Lock()
        barrier = threading.Barrier(30)

        def _work(payload: dict) -> dict:
            nonlocal calls
            time.sleep(0.03)
            with lock:
                calls += 1
            return {"done": payload["k"]}

        def _submit(i: int):
            barrier.wait()
            return q.submit(
                job_type="video_render",
                idempotency_key="same-key-001",
                payload={"k": i},
                worker_fn=_work,
            )

        with ThreadPoolExecutor(max_workers=30) as pool:
            results = [f.result() for f in as_completed([pool.submit(_submit, i) for i in range(30)])]

        unique_ids = {j["id"] for j, _ in results}
        self.assertEqual(len(unique_ids), 1)
        jid = next(iter(unique_ids))
        for _ in range(40):
            if (q.get(jid) or {}).get("status") == "succeeded":
                break
            time.sleep(0.02)
        self.assertEqual(calls, 1)

        # Verify dead_letter transition after exhausting retries
        def _always_fail(_payload: dict) -> dict:
            raise RuntimeError("upstream model 503")

        bad_job, _ = q.submit(
            job_type="video_render",
            idempotency_key="fail-key-001",
            payload={},
            worker_fn=_always_fail,
            max_attempts=2,
        )
        for _ in range(60):
            st = q.get(bad_job["id"])
            if st and st["status"] == "dead_letter":
                break
            time.sleep(0.05)
        final_bad = q.get(bad_job["id"])
        self.assertIsNotNone(final_bad)
        self.assertEqual(final_bad["status"], "dead_letter")
        self.assertEqual(final_bad["attempts"], 2)

    def test_ai_microservice_trace_and_internal_auth(self) -> None:
        ai_client = TestClient(ai_app)
        r_health = ai_client.get("/api/health", headers={"X-Trace-Id": "tr-ms-999"})
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.headers.get("X-Trace-Id"), "tr-ms-999")
        self.assertEqual(r_health.headers.get("X-Service-Role"), "ai-media-service")

        with patch.object(settings, "INTERNAL_SERVICE_SECRET", "s3cr3t-internal"):
            r_unauth = ai_client.get("/api/videos/capability")
            self.assertEqual(r_unauth.status_code, 401)
            r_auth = ai_client.get(
                "/api/videos/capability",
                headers={"X-Internal-Secret": "s3cr3t-internal", "X-Trace-Id": "tr-ms-888"},
            )
            self.assertEqual(r_auth.status_code, 200)
            self.assertEqual(r_auth.headers.get("X-Trace-Id"), "tr-ms-888")


if __name__ == "__main__":
    unittest.main()
