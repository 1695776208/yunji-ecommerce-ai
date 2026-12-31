"""视频生成 API：多引擎能力查询 + 单镜头独立试跑。"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field

from app.api.core import ApiError, ok
from app.config import settings
from app.services import task_queue, video_gen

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
            "supportsNativeAudio": video_gen.supports_native_audio(
                active_provider, active_model
            ),
            "endpoint": (
                settings.dashscope_base_url
                if active_provider == "dashscope"
                else (
                    settings.gemini_base_url
                    if active_provider in {"google", "google_veo"}
                    else settings.video_base_url
                )
            ),
            "size": (
                settings.DASHSCOPE_VIDEO_RESOLUTION
                if active_provider == "dashscope"
                else (
                    settings.GEMINI_VIDEO_RESOLUTION
                    if active_provider in {"google", "google_veo"}
                    else settings.VIDEO_SIZE
                )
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
                "主推「Google Flow（Omni 1.2 / Veo 3.1）」生成 9:16 竖屏真人实测口播宣传片，"
                "支持商品参考图高保真锁实物与一键同步微信小程序。"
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
    audio_mode: str = Form("tts"),
    image: UploadFile | None = File(None),
):
    """单镜头独立试跑：支持选择通义万相 / 智谱，支持原生口播模式。"""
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

    use_model = model.strip() or video_gen.default_model(target_provider)
    enable_audio = (
        audio_mode.strip().lower() == "native"
        and video_gen.supports_native_audio(target_provider, use_model)
    )
    try:
        result = await video_gen.generate(
            prompt,
            raw,
            mime,
            model=(model.strip() or None),
            provider=(provider.strip() or None),
            aspect_ratio=aspect_ratio,
            duration=duration,
            enable_audio=enable_audio,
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


class AsyncVideoJobIn(BaseModel):
    productId: str = ""
    storyboardId: str = ""
    prompt: str = ""
    idempotencyKey: str = ""
    metadata: dict = Field(default_factory=dict)


@router.post("/videos/jobs")
def submit_async_video_job(payload: AsyncVideoJobIn, request: Request):
    """幂等异步视频任务投递接口（带 Idempotency-Key 防连点重复扣费 + 状态机追踪）。"""
    idem_key = (
        request.headers.get("Idempotency-Key")
        or payload.idempotencyKey
        or f"vid-{payload.storyboardId or payload.productId or 'adhoc'}"
    ).strip()
    trace_id = getattr(request.state, "trace_id", "") or getattr(request.state, "request_id", "")

    def _worker(job_payload: dict) -> dict:
        return {
            "accepted": True,
            "productId": job_payload.get("productId", ""),
            "storyboardId": job_payload.get("storyboardId", ""),
            "renderer": "model" if video_gen.is_configured() else "ffmpeg-synthetic",
        }

    job, dedup = task_queue.task_queue.submit(
        job_type="video_render",
        idempotency_key=idem_key,
        payload=payload.model_dump(),
        worker_fn=_worker,
        max_attempts=2,
        trace_id=trace_id,
    )
    return ok({"job": job, "deduplicated": dedup}, request)


@router.get("/videos/jobs")
def list_async_video_jobs(request: Request, limit: int = Query(default=20, ge=1, le=100)):
    return ok(
        {
            "backend": task_queue.task_queue.backend(),
            "items": task_queue.task_queue.list_recent(limit=limit),
        },
        request,
    )


@router.get("/videos/jobs/{job_id}")
def get_async_video_job(job_id: str, request: Request):
    job = task_queue.task_queue.get(job_id)
    if not job:
        raise ApiError("异步任务不存在", 40460, 404)
    return ok(job, request)
