"""免费海报生图 + 分镜智能派发 + 海报首帧图生视频 单元测试（离线 Mock，不消耗额度）。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from PIL import Image

from app.config import settings
from app.services import image_gen, poster_planner, render, video_gen


def _make_png_bytes(width: int = 128, height: int = 224) -> bytes:
    """生成真实合法的大于 2KB 的 PNG 测试字节流。"""
    img = Image.new("RGB", (width, height), (47, 107, 255))
    # 加入渐变纹理，确保压缩后体积 > MIN_VALID_IMAGE_BYTES
    px = img.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * 7 + y * 3) % 256, (x * 5 + y * 11) % 256, (x * 13 + y * 2) % 256)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


FAKE_PNG = _make_png_bytes()


class _FakeResp:
    def __init__(self, status_code: int = 200, json_data=None, content: bytes = b"", text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.text = text or str(json_data or "")

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://example.test")
            resp = httpx.Response(self.status_code, request=req, text=self.text)
            raise httpx.HTTPStatusError("err", request=req, response=resp)

    def json(self):
        return self._json


class PosterPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_zhipu_free_poster_generation(self):
        captured: dict = {}

        class FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                captured["url"] = url
                captured["headers"] = headers
                captured["json"] = json
                return _FakeResp(
                    200,
                    {"data": [{"url": "https://cdn.example.test/generated.png"}]},
                )

            async def get(self, url, headers=None):
                captured["download_url"] = url
                return _FakeResp(200, content=FAKE_PNG)

        with (
            patch.object(settings, "IMAGE_MODEL", "cogview-3-flash"),
            patch.object(settings, "VISION_API_KEY", "test-zhipu-key"),
            patch.object(settings, "UPLOAD_DIR", self.tmp_path),
            patch.object(image_gen.httpx, "AsyncClient", side_effect=lambda **kw: FakeAsyncClient(**kw)),
        ):
            res = asyncio.run(
                image_gen.generate("便携蓝牙音箱户外木桌实拍海报", ratio="9:16", provider="zhipu")
            )

        self.assertTrue(captured["url"].endswith("/images/generations"))
        self.assertEqual(captured["json"]["model"], "cogview-3-flash")
        self.assertEqual(captured["json"]["size"], "768x1344")
        self.assertEqual(res["provider"], "zhipu")
        self.assertEqual(res["model"], "cogview-3-flash")
        self.assertTrue(res["url"].startswith("/uploads/poster-"))
        self.assertTrue(Path(res["path"]).exists())
        self.assertEqual((res["width"], res["height"]), (128, 224))

    def test_google_free_tier_zero_quota_error_message(self):
        class FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                return _FakeResp(
                    429,
                    text='{"error":{"message":"Rate limit exceeded for model gemini-nano-banana-2.1 (limit: 0 requests per day on Free Tier)."}}',
                )

        with (
            patch.object(settings, "GEMINI_API_KEY", "test-gem-key"),
            patch.object(settings, "GEMINI_IMAGE_MODEL", "gemini-nano-banana-2.1"),
            patch.object(image_gen, "_make_client", side_effect=lambda **kw: FakeAsyncClient(**kw)),
        ):
            with self.assertRaises(image_gen.ImageGenError) as ctx:
                asyncio.run(image_gen.generate("coffee mug", provider="google"))

        self.assertIn("配额为 0", str(ctx.exception))
        self.assertIn("CogView-3-Flash", str(ctx.exception))

    def test_poster_planning_fallback_five_distinct_roles(self):
        with patch.object(poster_planner.llm, "is_configured", return_value=False):
            specs = asyncio.run(
                poster_planner.plan_posters(
                    product_title="便携折叠露营椅",
                    visual_anchor="商品：便携折叠露营椅。黑色牛津布与铝合金支架",
                    shots=None,
                    count=5,
                    ratio="9:16",
                )
            )
        self.assertEqual(len(specs), 5)
        roles = [s["role"] for s in specs]
        self.assertEqual(len(set(roles)), 5)
        self.assertEqual(specs[0]["role"], "首图钩子")
        self.assertEqual(specs[2]["camera"], "特写")
        self.assertIn("禁止出现任何汉字", specs[0]["prompt"])

    def test_smart_dispatch_matches_cameras_and_roles(self):
        shots = [
            {"id": "sh-1", "seq": 1, "camera": "全景", "visual": "户外露营草地全景开场", "narration": "周末去露营"},
            {"id": "sh-2", "seq": 2, "camera": "中景", "visual": "展开露营椅展示整体造型", "narration": "两秒快速展开"},
            {"id": "sh-3", "seq": 3, "camera": "特写", "visual": "600D牛津布与加粗钢管材质细节特写", "narration": "透气耐磨支架稳"},
            {"id": "sh-4", "seq": 4, "camera": "中景", "visual": "坐上去喝咖啡的真实使用场景", "narration": "坐一下午不累腰"},
            {"id": "sh-5", "seq": 5, "camera": "俯拍", "visual": "折叠收纳袋俯拍美学陈列收尾", "narration": "89元闭眼冲"},
        ]
        posters = [
            {"id": "ps-1", "seq": 1, "storyboardId": "", "role": "首图钩子", "camera": "全景", "title": "户外露营草地开场", "prompt": "草地露营全景", "imageUrl": "/uploads/poster-1.png"},
            {"id": "ps-2", "seq": 2, "storyboardId": "", "role": "主体高光", "camera": "中景", "title": "露营椅正面高光", "prompt": "露营椅整体造型展示", "imageUrl": "/uploads/poster-2.png"},
            {"id": "ps-3", "seq": 3, "storyboardId": "", "role": "细节特写", "camera": "特写", "title": "牛津布钢管特写", "prompt": "材质细节微距特写", "imageUrl": "/uploads/poster-3.png"},
            {"id": "ps-4", "seq": 4, "storyboardId": "", "role": "使用场景", "camera": "中景", "title": "户外喝咖啡场景", "prompt": "露营使用体验中景", "imageUrl": "/uploads/poster-4.png"},
            {"id": "ps-5", "seq": 5, "storyboardId": "", "role": "氛围收尾", "camera": "俯拍", "title": "收纳陈列俯拍", "prompt": "俯拍收纳袋陈列", "imageUrl": "/uploads/poster-5.png"},
        ]
        assignments = poster_planner.match_posters_to_shots(shots, posters, storyboard_id="sb-test")
        self.assertEqual(len(assignments), 5)
        assigned_ids = [a["poster"]["id"] for a in assignments]
        # 5 个镜头各拿 1 张不同海报，不重复
        self.assertEqual(len(set(assigned_ids)), 5)
        by_shot = {a["shotId"]: a["poster"]["id"] for a in assignments}
        self.assertEqual(by_shot["sh-1"], "ps-1")
        self.assertEqual(by_shot["sh-3"], "ps-3")
        self.assertEqual(by_shot["sh-5"], "ps-5")

    def test_poster_shot_detection_and_i2v_prompt(self):
        shot_with_poster = SimpleNamespace(
            image="/uploads/poster-abc123.png",
            params=json.dumps({"posterId": "ps-123"}),
        )
        shot_plain = SimpleNamespace(
            image="/uploads/plain_product.jpg",
            params="{}",
        )
        self.assertTrue(render._shot_has_poster(shot_with_poster))
        self.assertFalse(render._shot_has_poster(shot_plain))

        prompt = render._ai_shot_prompt(
            "镜头缓慢推进展示材质纹理",
            "便携露营椅",
            camera="特写",
            with_reference_image=True,
            from_poster=True,
        )
        self.assertIn("以首帧商业海报画面为起点", prompt)
        self.assertIn("绝不生成任何文字", prompt)
        self.assertLessEqual(len(prompt), video_gen.MAX_PROMPT_CHARS_ZHIPU)
        self.assertEqual(video_gen.ZHIPU_FLASH_RATIO_SIZES["9:16"], "1080x1920")
        self.assertEqual(video_gen.ZHIPU_FLASH_RATIO_SIZES["16:9"], "1920x1080")
        self.assertEqual(video_gen.ZHIPU_FLASH_RATIO_SIZES["1:1"], "1024x1024")

    def test_poster_batch_sort_order_and_billing_flag(self):
        from datetime import datetime, timedelta
        from app.api.posters import sort_posters_by_batch_and_seq

        t0 = datetime(2026, 12, 13, 21, 0, 0)
        rows = [
            SimpleNamespace(id="old-1", batch_id="b-old", seq=1, created_at=t0),
            SimpleNamespace(id="new-5", batch_id="b-new", seq=5, created_at=t0 + timedelta(seconds=95)),
            SimpleNamespace(id="new-3", batch_id="b-new", seq=3, created_at=t0 + timedelta(seconds=75)),
            SimpleNamespace(id="new-1", batch_id="b-new", seq=1, created_at=t0 + timedelta(seconds=55)),
        ]
        ordered = sort_posters_by_batch_and_seq(rows)
        self.assertEqual([r.id for r in ordered], ["new-1", "new-3", "new-5", "old-1"])

        with patch.object(settings, "GEMINI_BILLING_ENABLED", False):
            google_img = [p for p in image_gen.list_providers() if p["id"] == "google"][0]
            self.assertTrue(google_img["disabled"])
            google_vid = [p for p in video_gen.list_providers() if p["id"] == "google"][0]
            self.assertTrue(google_vid["disabled"])


if __name__ == "__main__":
    unittest.main()
