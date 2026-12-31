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
        with (
            patch.object(settings, "DASHSCOPE_API_KEY", ""),
            patch.object(poster_planner.llm, "is_configured", return_value=False),
        ):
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
        self.assertEqual(specs[0]["role"], "品牌视觉大片")
        self.assertEqual(specs[1]["camera"], "特写")
        # 新版纯摄影 Prompt 不再拼接方括号、鞋底、山野岩石等跨品类写死垃圾
        self.assertNotIn("【同一件商品外观严格锁定】", specs[0]["prompt"])
        self.assertNotIn("鞋底", specs[1]["prompt"])
        self.assertNotIn("山野", specs[2]["prompt"])
        self.assertIn("85mm商业静物实拍摄影", specs[0]["prompt"])

        # 专业产品设计师 4 种纯中文高阶平面设计版式（零英文冗余、绝不拦腰截断标题、禁止描边发光）
        for style_key in ("editorial_serif", "swiss_left", "minimal_gallery", "flagship_pills"):
            flagship_prompt = poster_planner._compose_flagship_poster_prompt(
                "浅绿色冰丝面料与浅灰支撑底座U型午睡枕",
                "午后阳光洒落现代办公工位原木桌面，一旁浅景深虚化绿植与咖啡杯",
                title="午后小憩 醒来无压痕",
                subtitle="慢回弹记忆棉贴合承托 · 中空环抱不压臂",
                badges=["慢回弹记忆棉", "中空不压手臂", "冰感透气面料"],
                layout_style=style_key,
                color_palette="莫兰迪浅绿与暖米白",
                typography_tone="深橄榄灰",
            )
            self.assertIn("彻底去除参考图原有的所有促销文字", flagship_prompt)
            self.assertIn("'午后小憩 醒来无压痕'", flagship_prompt)
            self.assertIn("严禁白色描边", flagship_prompt)
            self.assertNotIn("High-end editorial brand campaign", flagship_prompt)
            self.assertTrue(image_gen._is_native_poster_prompt(flagship_prompt))

        # 验证专业产品设计师模式输出 productInsights 并使用纯中文自定义高阶版式
        captured_messages: dict = {}

        async def fake_chat_json(messages, **kwargs):
            captured_messages["messages"] = messages
            return {
                "storyTheme": "把云朵搬上工位",
                "subjectLock": "浅蓝灰U型记忆棉午睡枕",
                "styleBible": "亚朵星球级治愈系低饱和睡眠美学",
                "productInsights": ["中空环抱结构不压手臂", "慢回弹记忆棉贴合面部曲线", "冰感透气面料久睡不闷"],
                "posters": [
                    {
                        "seq": 1,
                        "role": "品牌视觉大片",
                        "camera": "全景",
                        "title": "把云朵搬上工位",
                        "subtitle": "中空环抱设计 · 午休从此不压臂不酸痛",
                        "badges": ["中空环抱结构", "慢回弹记忆棉", "透气凉感面料"],
                        "layoutStyle": "swiss_left",
                        "colorPalette": "莫兰迪浅灰蓝与暖米白",
                        "typographyTone": "深炭灰",
                        "prompt": "极简建筑几何百叶窗斜影落于浅米色微水泥台面，商品侧45度雕塑感陈列，柔和漫射主光与充裕空气感留白",
                    }
                ],
            }

        with (
            patch.object(settings, "DASHSCOPE_API_KEY", ""),
            patch.object(poster_planner.llm, "is_configured", return_value=True),
            patch.object(poster_planner.llm, "chat_json", side_effect=fake_chat_json),
        ):
            meta = asyncio.run(
                poster_planner.plan_posters_with_meta(
                    product_title="办公室午睡枕记忆棉工位趴睡枕",
                    visual_anchor="浅蓝U型记忆棉午睡枕",
                    count=1,
                    ratio="3:4",
                    native_typography=True,
                )
            )
        sys_msg = captured_messages["messages"][0]["content"]
        self.assertIn("首席产品视觉设计师", sys_msg)
        self.assertEqual(len(meta["productInsights"]), 3)
        self.assertIn("瑞士极简杂志左对齐", meta["posters"][0]["prompt"])
        self.assertIn("'把云朵搬上工位'", meta["posters"][0]["prompt"])

    def test_closeup_prompt_hardened_against_drift(self):
        lock = "米白色翻毛皮圆头厚底月亮靴"
        drifty = "微距特写材质与金属扣件，有水珠凝结，暖黄色灯光，上方留白20%叠加标题"
        prompt = poster_planner._compose_locked_prompt(lock, "自然窗光", drifty, camera="特写")
        self.assertNotIn("鞋底", prompt)
        self.assertNotIn("【特写防漂移】", prompt)
        self.assertNotIn("上方留白20%", prompt)
        self.assertNotIn("水珠", prompt)
        self.assertNotIn("暖黄", prompt)
        self.assertLessEqual(len(prompt), 260)
        old = poster_planner.reinforce_closeup_prompt("【本镜画面】微距特写金属扣件冷光")
        self.assertNotIn("【本镜画面】", old)
        self.assertIn("近景特写", old)

    def test_siliconflow_qwen_image_edit_payload(self):
        captured = {}

        class FakeResp:
            def __init__(self, data=None, content=b""):
                self._data = data or {}
                self.content = content

            def raise_for_status(self):
                return None

            def json(self):
                return self._data

        class FakeClient:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                captured["url"] = url
                captured["json"] = json
                return FakeResp(data={"images": [{"url": "https://example.com/sf_out.png"}]})

            async def get(self, url):
                from io import BytesIO
                from PIL import Image
                buf = BytesIO()
                Image.new("RGB", (64, 64), (220, 210, 200)).save(buf, format="PNG")
                # pad > 2048 bytes using a larger image if needed
                if len(buf.getvalue()) < 2200:
                    buf = BytesIO()
                    Image.effect_noise((128, 128), 30).convert("RGB").save(buf, format="PNG")
                return FakeResp(content=buf.getvalue())

        from io import BytesIO
        from PIL import Image
        ref_buf = BytesIO()
        Image.new("RGB", (100, 100), (240, 235, 225)).save(ref_buf, format="JPEG")

        with (
            patch.object(settings, "EMBEDDING_API_KEY", "sk-test-sf"),
            patch.object(settings, "EMBEDDING_API_BASE", "https://api.siliconflow.cn/v1"),
            patch.object(settings, "SILICONFLOW_IMAGE_MODEL", "Qwen/Qwen-Image-Edit"),
            patch.object(image_gen.httpx, "AsyncClient", FakeClient),
        ):
            res = asyncio.run(
                image_gen.generate(
                    "雪地漫步场景",
                    ratio="9:16",
                    provider="siliconflow",
                    reference_image_bytes=ref_buf.getvalue(),
                )
            )
        self.assertEqual(res["provider"], "siliconflow")
        self.assertEqual(res["model"], "Qwen/Qwen-Image-Edit")
        self.assertTrue(captured["url"].endswith("/images/generations"))
        self.assertTrue(captured["json"]["image"].startswith("data:image/jpeg;base64,"))
        self.assertIn("保留图中商品原本的外观", captured["json"]["prompt"])
        self.assertIn("negative_prompt", captured["json"])
        self.assertEqual(captured["json"]["image_size"], "928x1664")

    def test_dashscope_qwen_image_edit_payload(self):
        captured: dict = {}

        class FakeDashImgClient:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                captured["url"] = url
                captured["json"] = json
                return _FakeResp(
                    200,
                    {
                        "output": {
                            "choices": [
                                {"message": {"content": [{"image": "https://cdn.aliyun.test/qwen_out.jpg"}]}}
                            ]
                        }
                    },
                )

            async def get(self, url):
                return _FakeResp(200, content=FAKE_PNG)

        with (
            patch.object(settings, "DASHSCOPE_API_KEY", "sk-ws-test"),
            patch.object(settings, "DASHSCOPE_BASE_URL", "https://cn-beijing.maas.qianwenaiapi.com/api/v1"),
            patch.object(settings, "DASHSCOPE_IMAGE_MODEL", "qwen-image-2.0"),
            patch.object(settings, "UPLOAD_DIR", self.tmp_path),
            patch.object(image_gen.httpx, "AsyncClient", side_effect=lambda **kw: FakeDashImgClient(**kw)),
        ):
            res = asyncio.run(
                image_gen.generate(
                    "清晨阳光原木窗桌，柔和树影光斑，商品居中偏下自然摆放",
                    ratio="9:16",
                    provider="dashscope",
                    reference_image_bytes=FAKE_PNG,
                )
            )
        self.assertEqual(res["provider"], "dashscope")
        self.assertEqual(res["model"], "qwen-image-2.0")
        self.assertTrue(captured["url"].endswith("/services/aigc/multimodal-generation/generation"))
        content = captured["json"]["input"]["messages"][0]["content"]
        self.assertTrue(content[0]["image"].startswith("data:image/jpeg;base64,"))
        self.assertIn("保留图中商品原本的外观", content[1]["text"])
        self.assertIn("negative_prompt", captured["json"]["parameters"])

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
        self.assertIn("以首帧画面为自然起点", prompt)
        self.assertIn("严禁出现任何文字", prompt)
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

        img_ids = [p["id"] for p in image_gen.list_providers()]
        vid_ids = [p["id"] for p in video_gen.list_providers()]
        self.assertEqual(img_ids[0], "google_flow")
        self.assertNotIn("google", img_ids)
        self.assertNotIn("zhipu", img_ids)
        self.assertIn("dashscope", img_ids)
        self.assertNotIn("google", vid_ids)
        self.assertNotIn("google_veo", vid_ids)
        self.assertNotIn("zhipu", vid_ids)
        self.assertIn("google_flow", vid_ids)

    def test_tts_pronunciation_normalization_and_1688_filter(self):
        from app.services import shot_writer

        self.assertEqual(render.normalize_tts_text("快上1688抢购吧！"), "快上一六八八抢购吧！")
        # 带金额单位时保持数值读法
        self.assertEqual(render.normalize_tts_text("到手价1688元，618大促双11同价"), "到手价1688元，六一八大促双十一同价")
        self.assertEqual(render.normalize_tts_text("996打工人必备，3C数码"), "九九六打工人必备，三C数码")
        self.assertEqual(render.normalize_tts_text("客服热线400-888-1234"), "客服热线四零零八八八一二三四")

        facts_txt = shot_writer._facts_text([
            {"text": "售价 14 元"},
            {"text": "平台 1688"},
            {"text": "记忆棉慢回弹"},
        ])
        self.assertIn("售价 14 元", facts_txt)
        self.assertIn("记忆棉慢回弹", facts_txt)
        self.assertNotIn("1688", facts_txt)

    def test_dashscope_wan_payload_and_async_flow(self):
        self.assertEqual(video_gen._infer_provider_from_model("wan2.6-i2v-flash"), "dashscope")
        self.assertEqual(video_gen._infer_provider_from_model("wan2.2-i2v-flash"), "dashscope")
        self.assertEqual(video_gen._infer_provider_from_model("wan3.0-video"), "dashscope")

        p26 = video_gen._build_dashscope_payload(
            "白领在工位自然使用浅绿色趴睡枕午休",
            model="wan2.6-i2v-flash",
            image_data_uri="data:image/jpeg;base64,AAA",
            aspect_ratio="9:16",
            duration=5.0,
        )
        self.assertEqual(p26["model"], "wan2.6-i2v-flash")
        self.assertEqual(p26["input"]["img_url"], "data:image/jpeg;base64,AAA")
        self.assertFalse(p26["parameters"]["audio"])

        p30 = video_gen._build_dashscope_payload(
            "真人手持同款商品微笑推荐",
            model="wan3.0-video",
            image_data_uri="data:image/jpeg;base64,BBB",
            aspect_ratio="9:16",
            duration=6.0,
        )
        self.assertEqual(p30["input"]["media"][0]["url"], "data:image/jpeg;base64,BBB")
        self.assertEqual(p30["parameters"]["aspect_ratio"], "9:16")
        self.assertFalse(p30["parameters"]["generate_audio"])

        captured: dict = {}

        class FakeDashClient:
            def __init__(self, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url, headers=None, json=None):
                captured["submit_url"] = url
                captured["submit_headers"] = headers
                captured["submit_json"] = json
                return _FakeResp(200, {"output": {"task_id": "ds-task-9988"}})

            async def get(self, url, headers=None):
                captured["poll_url"] = url
                return _FakeResp(
                    200,
                    {"output": {"task_status": "SUCCEEDED", "video_url": "https://cdn.aliyun.test/out.mp4"}},
                )

        async def fake_download(url, dest, headers=None):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"\x00" * 4096)
            return dest

        with (
            patch.object(settings, "DASHSCOPE_API_KEY", "sk-ws-test"),
            patch.object(settings, "DASHSCOPE_BASE_URL", "https://cn-beijing.maas.qianwenaiapi.com/api/v1"),
            patch.object(settings, "DASHSCOPE_VIDEO_MODEL", "wan2.6-i2v-flash"),
            patch.object(settings, "MEDIA_DIR", self.tmp_path),
            patch.object(video_gen, "_make_client", side_effect=lambda **kw: FakeDashClient(**kw)),
            patch.object(video_gen, "_download_url", side_effect=fake_download),
        ):
            res = asyncio.run(
                video_gen.generate(
                    "员工在工位使用趴睡枕轻松午休",
                    image_bytes=FAKE_PNG,
                    provider="dashscope",
                    model="wan2.6-i2v-flash",
                )
            )
        self.assertEqual(captured["submit_headers"]["X-DashScope-Async"], "enable")
        self.assertTrue(captured["submit_url"].endswith("/services/aigc/video-generation/video-synthesis"))
        self.assertTrue(captured["poll_url"].endswith("/tasks/ds-task-9988"))
        self.assertEqual(res["provider"], "dashscope")
        self.assertEqual(res["model"], "wan2.6-i2v-flash")
        self.assertTrue(Path(res["path"]).exists())

    def test_storyboard_pain_shot_skips_product_and_ecommerce_poster_layout(self):
        from app.services import poster_composer

        # 痛点镜（第1/2镜）不强行塞商品；使用镜（第4镜）需要商品
        self.assertFalse(
            poster_planner._shot_needs_product("办公室工位，员工趴在桌上睡觉，手臂压出红印", "午休趴桌睡手麻脖子酸", seq=1)
        )
        self.assertTrue(
            poster_planner._shot_needs_product("员工使用趴睡枕，脸部贴合枕头放松", "脸部有支撑不压麻", seq=4)
        )

        # 淘宝/京东卖点海报高清叠加排版
        with patch.object(settings, "UPLOAD_DIR", self.tmp_path):
            laid = poster_composer.overlay_ecommerce_layout(
                FAKE_PNG,
                title="冰丝透气办公趴睡枕",
                subtitle="工位午休不压手不酸脖",
                highlights=["慢回弹记忆棉", "可拆洗冰丝套", "源头工厂现货"],
                price_text="¥14",
                role_tag="核心卖点",
            )
        self.assertTrue(laid["url"].startswith("/uploads/poster-ecom-"))
        self.assertTrue(Path(laid["path"]).exists())
        self.assertGreater(laid["bytes"], 1000)

    def test_director_continuity_script_and_chained_prompt(self):
        from app.services import shot_writer

        bible = shot_writer._normalize_bible(
            {
                "characterAnchor": "26岁中国女白领，齐肩黑发低马尾，穿米白色针织开衫",
                "sceneAnchor": "靠窗原木办公室工位，午后暖阳从左侧百叶窗斜射",
                "productAnchor": "浅绿色冰丝记忆棉趴睡枕",
                "realismStyle": "35mm胶片实拍质感，自然窗光，真实皮肤肌理，拒绝AI塑料磨皮",
                "storyArc": "趴桌痛点→同事推荐→上手午休→醒来神清气爽",
            },
            "办公趴睡枕",
        )
        long_visual = (
            "中近景固定机位微推进，26岁中国女白领齐肩黑发低马尾穿米白色针织开衫，"
            "在靠窗原木办公室工位上将浅绿色冰丝趴睡枕轻放桌面，双手自然穿过中空洞，"
            "脸颊轻贴枕面缓缓闭眼放松，午后暖阳斜射勾勒出细腻织物纹理与真实皮肤光泽。"
        )
        normalized = shot_writer._normalize(
            [
                {"duration": 3.0, "visual": "工位趴硬桌手麻揉脖子", "narration": "每次趴桌睡醒胳膊麻到抬不起来？", "caption": "趴桌睡手麻脖子酸", "camera": "中景", "needsProduct": False, "chainFromPrev": False},
                {"duration": 4.0, "visual": long_visual, "narration": "试试这个趴睡枕，手臂穿过完全不压着", "caption": "手臂不压麻", "camera": "近景", "needsProduct": True, "chainFromPrev": True, "bridge": "承接镜1揉脖子动作自然拿起枕头", "actionArc": "拿起放下→脸颊贴合→放松微笑"},
            ],
            bible=bible,
        )
        # 放宽 visual 上限，不再在 60 字处粗暴截断
        self.assertGreater(len(normalized[1]["visual"]), 90)
        cont = normalized[1]["params"]["continuity"]
        self.assertEqual(cont["characterAnchor"], bible["characterAnchor"])
        self.assertTrue(cont["chainFromPrev"])
        self.assertFalse(normalized[0]["params"]["continuity"]["needsProduct"])

        chained_prompt = render._ai_shot_prompt(
            normalized[1]["visual"],
            "办公趴睡枕",
            camera="近景",
            with_reference_image=True,
            provider="dashscope",
            continuity=cont,
            chained_from_prev=True,
        )
        self.assertIn("无缝衔接上一镜头末帧画面", chained_prompt)
        self.assertIn("26岁中国女白领", chained_prompt)
        self.assertIn("35mm胶片实拍质感", chained_prompt)
        self.assertIn("严禁AI塑料磨皮感", chained_prompt)

    def test_product_orm_has_safe_highlight_fields(self):
        from app.models import Product

        p = Product(id="p-test", title="午睡趴睡枕", price=14.0, stock=3, sales=50, supplier="义乌源头厂")
        self.assertEqual(int(getattr(p, "stock", 0) or 0), 3)
        self.assertEqual(int(getattr(p, "sales", 0) or 0), 50)
        self.assertEqual(str(getattr(p, "supplier", "") or "").strip(), "义乌源头厂")

    def test_native_audio_switch_prompt_and_clean_reference(self):
        # 1) 模型级原生音频能力判断
        self.assertTrue(video_gen.supports_native_audio("dashscope", "wan2.6-i2v-flash"))
        self.assertTrue(video_gen.supports_native_audio("dashscope", "wan3.0-video"))
        self.assertFalse(video_gen.supports_native_audio("dashscope", "wan2.2-i2v-flash"))
        self.assertFalse(video_gen.supports_native_audio("zhipu", "cogvideox-flash"))

        # 2) enable_audio=True 时解禁 payload 中的音频开关
        p26_on = video_gen._build_dashscope_payload(
            "主播手持商品讲解",
            model="wan2.6-i2v-flash",
            image_data_uri="data:image/jpeg;base64,AAA",
            enable_audio=True,
        )
        self.assertTrue(p26_on["parameters"]["audio"])
        p30_on = video_gen._build_dashscope_payload(
            "主播手持商品讲解",
            model="wan3.0-video",
            image_data_uri="data:image/jpeg;base64,BBB",
            enable_audio=True,
        )
        self.assertTrue(p30_on["parameters"]["generate_audio"])

        # 3) 原生配音/口播 Prompt 不再写「无旁白对白」，并自动区分面对镜头口播与商业广告旁白（含 1688 读音归一化）
        native_prompt = render._ai_shot_prompt(
            "女白领面对镜头微笑自然展示趴睡枕",
            "办公趴睡枕",
            camera="近景",
            with_reference_image=True,
            provider="dashscope",
            narration="快上1688看看这款午睡枕",
            audio_mode="native",
        )
        self.assertNotIn("无旁白对白", native_prompt)
        self.assertIn("口型精准同步", native_prompt)
        self.assertIn("一六八八", native_prompt)
        vo_prompt = render._ai_shot_prompt(
            "多镜头商业大片。镜头1[0-5秒]电影光影掠过保温杯杯身；镜头2[5-15秒]纤手拧开杯盖热气升腾",
            "316L保温杯",
            with_reference_image=True,
            provider="dashscope",
            narration="长效锁温，质感随行",
            audio_mode="native",
        )
        self.assertIn("多镜头高级商业品牌广告大片", vo_prompt)
        self.assertIn("商业广告旁白", vo_prompt)

        # 4) 原生口播单镜时长估算映射到 5s / 8s / 10s
        self.assertEqual(render._estimate_native_duration("十个字以内短口播"), 5.0)
        self.assertEqual(render._estimate_native_duration("这是一段大约三十个字左右的电商带货口播讲解用来测试八秒档位"), 8.0)

        # 5) 商品原图去字参考图（generate_clean_reference）
        async def fake_gen(prompt, **kw):
            out = self.tmp_path / "poster-tmp-123.jpg"
            out.write_bytes(FAKE_PNG)
            return {
                "url": "/uploads/poster-tmp-123.jpg",
                "filename": "poster-tmp-123.jpg",
                "path": str(out),
                "provider": "siliconflow",
                "model": "Qwen/Qwen-Image-Edit",
                "ratio": "9:16",
            }

        with (
            patch.object(settings, "EMBEDDING_API_KEY", "sk-test-sf"),
            patch.object(settings, "EMBEDDING_API_BASE", "https://api.siliconflow.cn/v1"),
            patch.object(settings, "UPLOAD_DIR", self.tmp_path),
            patch.object(image_gen, "generate", side_effect=fake_gen),
        ):
            clean = asyncio.run(image_gen.generate_clean_reference(FAKE_PNG, product_title="办公趴睡枕"))
        self.assertTrue(clean["url"].startswith("/uploads/clean-ref-"))
        self.assertTrue(Path(clean["path"]).exists())

    def test_chat_edit_poster_shot_and_pool_isolation(self):
        from fastapi.testclient import TestClient
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool

        from app.api import posters as posters_api
        from app.api import storyboards as sb_api
        from app.db import Base, get_db
        from app.main import app
        from app.models import PosterAsset, Product, Storyboard, StoryboardShot

        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        SessionTesting = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = SessionTesting()
        try:
            prod = Product(id="p-iso", title="办公午睡枕", price=29.9, stock=100, platform="1688")
            sb = Storyboard(id="sb-iso", product_id="p-iso", product_title="办公午睡枕", ratio="9:16")
            shot = StoryboardShot(
                id="sh-iso-1",
                storyboard_id="sb-iso",
                seq=1,
                start=0.0,
                duration=4.0,
                camera="中景",
                visual="女生在工位上",
                narration="原口播",
                caption="原字幕",
            )
            p_factory = PosterAsset(
                id="ps-factory",
                batch_id="pb-1",
                product_id="p-iso",
                storyboard_id="",
                seq=1,
                role="品牌视觉大片",
                camera="全景",
                title="把云朵搬上工位",
                prompt="精准中文排版规范：主标题 '把云朵搬上工位'",
                image_url="/uploads/poster-factory.jpg",
                ratio="3:4",
                provider="dashscope",
                model="qwen-image-2.0",
            )
            p_sb = PosterAsset(
                id="ps-sb",
                batch_id="pb-2",
                product_id="p-iso",
                storyboard_id="sb-iso",
                seq=1,
                role="镜1剧照",
                camera="中景",
                title="午休剧照",
                prompt="真实亚洲女生在办公室自然使用午睡枕的电影剧照",
                image_url="/uploads/poster-sb.jpg",
                ratio="9:16",
                provider="dashscope",
                model="qwen-image-2.0",
            )
            db.add_all([prod, sb, shot, p_factory, p_sb])
            db.commit()

            def _override_db():
                s = SessionTesting()
                try:
                    yield s
                finally:
                    s.close()

            app.dependency_overrides[get_db] = _override_db
            client = TestClient(app)

            # 1) 视频工厂剧照池严格只返本分镜无字剧照，不混入海报工厂大字海报
            r_sb_pool = client.get("/api/posters?storyboard_id=sb-iso&exclude_ecom=true")
            self.assertEqual(r_sb_pool.status_code, 200)
            sb_ids = [x["id"] for x in r_sb_pool.json()["data"]]
            self.assertEqual(sb_ids, ["ps-sb"])

            # 2) 海报工厂只返商品海报，不混入视频工厂剧照
            r_pf_pool = client.get("/api/posters?product_id=p-iso&poster_only=true")
            self.assertEqual(r_pf_pool.status_code, 200)
            pf_ids = [x["id"] for x in r_pf_pool.json()["data"]]
            self.assertEqual(pf_ids, ["ps-factory"])

            # 3) 对话改图（Nano Banana 式）
            async def fake_gen(prompt, **kw):
                self.assertIn("把文字改成深炭灰", prompt)
                return {
                    "url": "/uploads/poster-edited.jpg",
                    "provider": "dashscope",
                    "model": "qwen-image-2.0",
                    "ratio": "3:4",
                }

            with (
                patch.object(posters_api.image_gen, "is_configured", return_value=True),
                patch.object(posters_api.image_gen, "generate", side_effect=fake_gen),
            ):
                r_edit = client.post(
                    "/api/posters/ps-factory/chat-edit",
                    json={"instruction": "把文字改成深炭灰，背景更柔和"},
                )
            self.assertEqual(r_edit.status_code, 200)
            self.assertEqual(r_edit.json()["data"]["poster"]["imageUrl"], "/uploads/poster-edited.jpg")

            # 4) 视频工厂单镜对话改写
            async def fake_chat_json(messages, **kw):
                return {
                    "visual": "近景：办公室女生午休醒来伸懒腰，笑着举起浅绿午睡枕推荐",
                    "narration": "午休趴这个睡真的太舒服了，醒来手一点都不麻",
                    "caption": "醒来手完全不麻",
                    "camera": "近景",
                    "needsProduct": True,
                    "reply": "已改为女生午休醒来自然推荐，口播更口语亲切",
                }

            with (
                patch.object(settings, "DASHSCOPE_API_KEY", ""),
                patch.object(sb_api.llm, "is_configured", return_value=True),
                patch.object(sb_api.llm, "chat_json", side_effect=fake_chat_json),
            ):
                r_shot = client.post(
                    "/api/storyboards/sb-iso/shots/sh-iso-1/chat-edit",
                    json={"instruction": "改成女生午休醒来笑着推荐，口播更口语"},
                )
            self.assertEqual(r_shot.status_code, 200)
            body = r_shot.json()["data"]
            self.assertIn("午休醒来", body["shots"][0]["visual"])
            self.assertEqual(body["shots"][0]["narration"], "")
            self.assertIn("口语亲切", body["reply"])

            # 5) Embedding 报 402 余额不足时 rag.search 优雅降级返回 []，绝不抛 500
            from app.services import rag as rag_svc

            with patch.object(rag_svc.embedding, "encode_one", side_effect=RuntimeError("HTTP 402 balance insufficient")):
                self.assertEqual(rag_svc.search(db, "午睡枕"), [])

            # 6) 一镜到底 10 秒剧本生成（mode=single）不依赖 RAG，产出单镜 10s + AI 原生口播
            from app.services import shot_writer

            async def fake_one_shot_json(messages, **kw):
                return {
                    "directorBible": {
                        "characterAnchor": "26岁都市女白领，米白针织衫",
                        "sceneAnchor": "午后自然窗光现代原木办公工位",
                        "productAnchor": "浅绿冰丝U型记忆棉午睡枕",
                        "realismStyle": "35mm自然光电影实拍",
                        "storyArc": "趴桌酸痛→拿出午睡枕按压→舒适趴睡微笑安利",
                    },
                    "shot": {
                        "camera": "中景",
                        "visual": "一镜到底中景推进：女白领在阳光工位揉着酸痛脖子，随即拿出浅绿U型午睡枕双手按压展示慢回弹，自然趴靠上去露出放松微笑",
                        "narration": "中午趴桌子睡总是手麻脖子酸，换上这个中空环抱记忆棉午睡枕，软弹透气不压手，睡醒下午精神满满！",
                        "caption": "午休环抱不压手 慢回弹更透气",
                    },
                    "rationale": "10秒一镜到底丝滑展示痛点与慢回弹卖点",
                }

            with (
                patch.object(settings, "DASHSCOPE_API_KEY", ""),
                patch.object(shot_writer.llm, "is_configured", return_value=True),
                patch.object(shot_writer.llm, "chat_json", side_effect=fake_one_shot_json),
            ):
                r_single = client.post("/api/storyboards/sb-iso/generate?mode=single&duration=10")
            self.assertEqual(r_single.status_code, 200)
            s_data = r_single.json()["data"]
            self.assertEqual(len(s_data["shots"]), 1)
            self.assertEqual(s_data["shots"][0]["duration"], 10.0)
            self.assertIn("慢回弹", s_data["shots"][0]["visual"])
            self.assertEqual(s_data["shots"][0]["narration"], "")

            # 7) 验证 HappyWan-Prime / Wan2.7-R2V / Wan2.6-I2V-Flash 15s 原生多镜头协议
            p_hw = video_gen._build_dashscope_payload(
                "15秒多镜头高端商业大片",
                model="happywan-prime",
                image_data_uri="data:image/jpeg;base64,CCC",
                aspect_ratio="9:16",
                duration=15.0,
                enable_audio=True,
            )
            self.assertEqual(p_hw["input"]["reference_images"][0], "data:image/jpeg;base64,CCC")
            self.assertEqual(p_hw["parameters"]["duration"], 15)
            self.assertEqual(p_hw["parameters"]["resolution"], "720p")
            self.assertTrue(p_hw["parameters"]["generate_audio"])

            # 8) 验证 POST /api/posters/plan 免费预策划接口（0 生图费用，返回可编辑 drafts）
            async def fake_plan_qwen(sys_p, user_p, **kw):
                return (
                    {
                        "storyTheme": "把云朵搬上工位",
                        "subjectLock": "浅蓝灰U型记忆棉午睡枕",
                        "styleBible": "极简柔和自然窗光",
                        "productInsights": ["中空环抱不压臂", "慢回弹记忆棉", "透气凉感面料"],
                        "posters": [
                            {
                                "seq": 1,
                                "role": "品牌视觉大片",
                                "camera": "全景",
                                "title": "把云朵搬上工位",
                                "subtitle": "中空环抱设计 · 午休从此不压臂",
                                "badges": ["中空环抱", "慢回弹棉", "透气凉感"],
                                "layoutStyle": "flagship_pills",
                                "colorPalette": "浅蓝灰与暖米白",
                                "typographyTone": "深炭灰",
                                "prompt": "午后暖阳洒落浅色原木工位桌面，主体侧45度陈列，顶部柔和留白",
                            }
                        ],
                    },
                    "qwen4-max",
                )

            with patch.object(shot_writer, "call_qwen_director_json", side_effect=fake_plan_qwen):
                r_plan = client.post(
                    "/api/posters/plan",
                    json={"productId": "p-iso", "count": 1, "ratio": "3:4", "ecommerceLayout": True},
                )
            self.assertEqual(r_plan.status_code, 200)
            p_body = r_plan.json()["data"]
            self.assertEqual(p_body["plannerModel"], "qwen4-max")
            self.assertEqual(len(p_body["drafts"]), 1)
            self.assertIn("把云朵搬上工位", p_body["drafts"][0]["prompt"])

            # 9) 验证魔搭社区 ModelScope 免费异步生图（X-ModelScope-Async-Mode + image_url 列表 + 阅后即焚 SUCCEED）
            captured_ms: dict = {}

            class _FakeMsResp:
                def __init__(self, status_code: int, payload: dict | None = None, content: bytes = b""):
                    self.status_code = status_code
                    self._payload = payload or {}
                    self.content = content
                    self.text = str(self._payload)

                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise RuntimeError(f"HTTP {self.status_code}")

                def json(self):
                    return self._payload

            class FakeMsClient:
                def __init__(self, **kw):
                    self.polls = 0

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                async def post(self, url, headers=None, json=None):
                    captured_ms["post_url"] = url
                    captured_ms["post_headers"] = headers
                    captured_ms["post_json"] = json
                    return _FakeMsResp(200, {"task_id": "ms-task-001", "task_status": "RUNNING"})

                async def get(self, url, headers=None):
                    if "/tasks/" in url:
                        captured_ms["poll_headers"] = headers
                        return _FakeMsResp(
                            200,
                            {
                                "task_status": "SUCCEED",
                                "output_images": ["https://modelscope.test/out.png"],
                            },
                        )
                    return _FakeMsResp(200, content=FAKE_PNG)

            async def _no_sleep(_sec):
                return None

            with (
                patch.object(settings, "MODELSCOPE_API_KEY", "ms-test-token"),
                patch.object(settings, "MODELSCOPE_BASE_URL", "https://api-inference.modelscope.cn/v1"),
                patch.object(settings, "MODELSCOPE_IMAGE_MODEL", "Qwen/Qwen-Image-Edit"),
                patch.object(settings, "UPLOAD_DIR", self.tmp_path),
                patch.object(image_gen.httpx, "AsyncClient", side_effect=lambda **kw: FakeMsClient(**kw)),
                patch.object(image_gen.asyncio, "sleep", side_effect=_no_sleep),
            ):
                ms_res = asyncio.run(
                    image_gen.generate(
                        "彻底去除参考图原有的所有促销文字，放在清晨原木桌上",
                        ratio="3:4",
                        provider="modelscope",
                        reference_image_bytes=FAKE_PNG,
                    )
                )
            self.assertEqual(ms_res["provider"], "modelscope")
            self.assertEqual(ms_res["model"], "Qwen/Qwen-Image-Edit")
            self.assertEqual(captured_ms["post_headers"]["X-ModelScope-Async-Mode"], "true")
            self.assertTrue(isinstance(captured_ms["post_json"]["image_url"], list))
            self.assertEqual(captured_ms["poll_headers"]["X-ModelScope-Task-Type"], "image_generation")
            p27_r2v = video_gen._build_dashscope_payload(
                "多镜头商业大片。镜头1[0-5秒]光影开场；镜头2[5-15秒]手部演示材质细节",
                model="wan2.7-r2v",
                image_data_uri="data:image/jpeg;base64,AAA",
                aspect_ratio="9:16",
                duration=15.0,
                enable_audio=True,
            )
            self.assertEqual(p27_r2v["parameters"]["duration"], 15)
            self.assertEqual(p27_r2v["input"]["media"][0]["type"], "reference_image")
            self.assertNotIn("shot_type", p27_r2v["parameters"])

            p26_multi = video_gen._build_dashscope_payload(
                "多镜头商业大片。镜头1[0-5秒]全景；镜头2[5-15秒]特写",
                model="wan2.6-i2v-flash",
                image_data_uri="data:image/jpeg;base64,BBB",
                duration=15.0,
                enable_audio=True,
            )
            self.assertEqual(p26_multi["parameters"]["duration"], 15)
            self.assertEqual(p26_multi["parameters"]["shot_type"], "multi")
            self.assertTrue(p26_multi["parameters"]["audio"])
            self.assertEqual(render._estimate_native_duration("短旁白", 15.0), 15.0)
        finally:
            app.dependency_overrides.pop(get_db, None)
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
