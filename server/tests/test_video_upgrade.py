"""短视频多引擎升级单元测试（离线 Mock，不消耗真实 API 额度）。"""
from __future__ import annotations

import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.config import settings
from app.services import render, video_gen


FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data=None, content: bytes = b""):
        self.status_code = status_code
        self._json = json_data
        self._content = content
        self.text = str(json_data or "")

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://example.test")
            resp = httpx.Response(self.status_code, request=req, text=self.text)
            raise httpx.HTTPStatusError("err", request=req, response=resp)

    def json(self):
        return self._json

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def aiter_bytes(self, chunk_size: int = 65536):
        yield self._content


class VideoUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_provider_resolution_and_concurrency(self):
        self.assertEqual(video_gen.resolve_provider("google"), "google")
        self.assertEqual(video_gen.resolve_provider(None, "gemini-omni-1.2-flash"), "google")
        self.assertEqual(video_gen.resolve_provider(None, "veo-3.1-fast-generate-001"), "google_veo")
        self.assertEqual(video_gen.resolve_provider(None, "cogvideox-flash"), "zhipu")

        # 智谱免费版强制单并发，Google 支持配置并发
        self.assertEqual(video_gen.recommended_concurrency("zhipu", "cogvideox-flash"), 1)
        self.assertGreaterEqual(video_gen.recommended_concurrency("google", "gemini-omni-1.2-flash"), 1)

        # 参考图默认策略：Google 默认开启，智谱 flash 默认关闭
        self.assertTrue(video_gen.supports_reference_image("google"))
        self.assertFalse(video_gen.supports_reference_image("zhipu", "cogvideox-flash"))
        self.assertTrue(video_gen.supports_reference_image("zhipu", "cogvideox-3"))

    def test_google_interactions_inline_and_image_input(self):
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
                return _FakeResponse(
                    200,
                    {"id": "int-abc12345", "status": "in_progress"},
                )

            async def get(self, url, headers=None):
                captured["poll_url"] = url
                return _FakeResponse(
                    200,
                    {
                        "id": "int-abc12345",
                        "status": "completed",
                        "steps": [
                            {
                                "type": "model_output",
                                "content": [
                                    {
                                        "type": "video",
                                        "mime_type": "video/mp4",
                                        "data": base64.b64encode(FAKE_MP4).decode(),
                                    }
                                ],
                            }
                        ],
                    },
                )

        with (
            patch.object(settings, "GEMINI_API_KEY", "test-gemini-key"),
            patch.object(settings, "GEMINI_VIDEO_MODEL", "gemini-omni-1.2-flash"),
            patch.object(settings, "MEDIA_DIR", self.tmp_path),
            patch.object(settings, "VIDEO_POLL_INTERVAL", 0.01),
            patch.object(video_gen, "_make_client", side_effect=lambda **kw: FakeAsyncClient(**kw)),
        ):
            res = asyncio.run(
                video_gen.generate(
                    "户外蓝牙音箱特写镜头",
                    image_bytes=b"\xff\xd8\xff\xe0fakejpg",
                    mime="image/jpeg",
                    provider="google",
                    aspect_ratio="9:16",
                    duration=6.2,
                )
            )

        self.assertTrue(captured["url"].endswith("/v1beta/interactions"))
        self.assertEqual(captured["headers"]["x-goog-api-key"], "test-gemini-key")
        self.assertIsInstance(captured["json"]["input"], list)
        self.assertEqual(captured["json"]["input"][0]["type"], "image")
        self.assertEqual(captured["json"]["input"][1]["type"], "text")
        self.assertNotIn("background", captured["json"])
        self.assertEqual(captured["json"]["response_format"]["aspect_ratio"], "9:16")
        self.assertEqual(captured["json"]["response_format"]["duration"], "6s")
        self.assertEqual(res["provider"], "google")
        self.assertTrue(Path(res["path"]).exists())
        self.assertEqual(res["bytes"], len(FAKE_MP4))

    def test_google_interactions_uri_download(self):
        class FakeAsyncClient:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                return _FakeResponse(
                    200,
                    {
                        "id": "int-uri999",
                        "status": "completed",
                        "outputs": [
                            {
                                "type": "video",
                                "mime_type": "video/mp4",
                                "uri": "https://generativelanguage.googleapis.com/v1beta/files/vid123",
                            }
                        ],
                    },
                )

            async def get(self, url, headers=None):
                return _FakeResponse(200, {"name": "files/vid123", "state": "ACTIVE"})

            def stream(self, method, url, headers=None):
                return _FakeResponse(200, content=FAKE_MP4)

        with (
            patch.object(settings, "GEMINI_API_KEY", "test-gemini-key"),
            patch.object(settings, "MEDIA_DIR", self.tmp_path),
            patch.object(video_gen, "_make_client", side_effect=lambda **kw: FakeAsyncClient(**kw)),
        ):
            res = asyncio.run(video_gen.generate("纯文生测试镜头", provider="google"))

        self.assertEqual(res["provider"], "google")
        self.assertEqual(res["bytes"], len(FAKE_MP4))
        self.assertIn("files/vid123", res["sourceUrl"])

    def test_bgm_synthesis_and_prompt(self):
        bgm_file = render._prepare_bgm_audio("cheerful", 5.0, self.tmp_path)
        self.assertIsNotNone(bgm_file)
        assert bgm_file is not None
        p = Path(bgm_file)
        self.assertTrue(p.exists())
        self.assertGreater(p.stat().st_size, 10000)

        self.assertIsNone(render._prepare_bgm_audio("none", 5.0, self.tmp_path))

        p_ref = render._ai_shot_prompt("溪水边拿起音箱", "便携蓝牙音箱", camera="特写", with_reference_image=True)
        self.assertIn("参考图片", p_ref)
        self.assertIn("特写", p_ref)


if __name__ == "__main__":
    unittest.main()
