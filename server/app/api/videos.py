"""视频生成 API：多引擎能力查询 + 单镜头独立试跑。"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile

from app.api.core import ApiError, ok
from app.config import settings
from app.services import video_gen

logger = logging.getLogger(__name__)
router = APIRouter(tags=["视频"])

MAX_IMAGE_MB = 10


@router.get("/videos/capability")
def capability(request: Request):
    active_provider = settings.active_video_provider
    active_model = settings.active_video_model
    configured = video_gen.is_configured()
    providers = video_gen.list_providers()
    return ok(
        {
            "configured": configured,
            "provider": active_provider,
            "model": active_model,
            "providers": providers,
            "proxyConfigured": bool((settings.VIDEO_PROXY or "").strip()),
            "concurrency": video_gen.recommended_concurrency(active_provider, active_model),
            "supportsReferenceImage": video_gen.supports_reference_image(
                active_provider, active_model
            ),
            "endpoint": (
                settings.gemini_base_url
                if active_provider in {"google", "google_veo"}
                else settings.video_base_url
            ),
            "size": (
                settings.GEMINI_VIDEO_RESOLUTION
                if active_provider in {"google", "google_veo"}
                else settings.VIDEO_SIZE
            ),
            "fps": settings.VIDEO_FPS,
            "quality": settings.VIDEO_QUALITY,
            "timeout": settings.VIDEO_TIMEOUT,
            "renderer": "model" if configured else "ffmpeg-synthetic",
            "reason": "" if configured else video_gen.reason_unavailable(active_provider),
            "bgmOptions": [
                {"value": "cheerful", "label": "轻快电商（自动混音）"},
                {"value": "tech", "label": "科技感（自动混音）"},
                {"value": "none", "label": "无背景音乐"},
            ],
            "note": (
                "默认推荐「智谱免费 CogView-3-Flash 5张海报 + 智谱免费 CogVideoX 图生视频」零费用全链路；"
                "同时兼容 Google Gemini Omni / Veo 通道（绑定结算后可切换）"
            ),
        },
        request,
    )


@router.post("/videos/generate-shot")
async def generate_shot(
    request: Request,
    prompt: str = Form(""),
    provider: str = Form(""),
    model: str = Form(""),
    aspect_ratio: str = Form("9:16"),
    duration: float = Form(5.0),
    image: UploadFile | None = File(None),
):
    """单镜头独立试跑：支持选择 Google Gemini / Veo / 智谱，图生视频优先。"""
    target_provider = video_gen.resolve_provider(provider.strip() or None, model.strip() or None)
    if not video_gen.is_configured(target_provider):
        raise ApiError(video_gen.reason_unavailable(target_provider), code=40002, status=503)

    raw = None
    mime = "image/jpeg"
    if image is not None:
        raw = await image.read()
        if len(raw) > MAX_IMAGE_MB * 1024 * 1024:
            raise ApiError(f"图片超过 {MAX_IMAGE_MB}MB", code=40003, status=413)
        mime = image.content_type or "image/jpeg"
        if not mime.startswith("image/"):
            raise ApiError(f"不支持的图片类型: {mime}", code=40004)

    if not prompt.strip() and not raw:
        raise ApiError("prompt 与 image 不能同时为空", code=40005)

    try:
        result = await video_gen.generate(
            prompt,
            raw,
            mime,
            model=(model.strip() or None),
            provider=(provider.strip() or None),
            aspect_ratio=aspect_ratio,
            duration=duration,
        )
    except video_gen.VideoNotConfigured as exc:
        raise ApiError(str(exc), code=40002, status=503) from exc
    except video_gen.VideoGenError as exc:
        logger.warning("video generate failed: %s", exc)
        raise ApiError(str(exc), code=40006, status=502) from exc

    name = Path(result["path"]).name
    return ok(
        {
            "taskId": result["taskId"],
            "videoUrl": f"/media/{name}",
            "sourceUrl": result["sourceUrl"],
            "cover": result["cover"],
            "bytes": result["bytes"],
            "provider": result.get("provider") or target_provider,
            "model": result.get("model") or model.strip() or video_gen.default_model(target_provider),
        },
        request,
    )
