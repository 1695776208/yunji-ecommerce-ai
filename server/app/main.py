"""FastAPI 入口：统一响应包 / 请求 ID / 错误映射 / 静态媒体。"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.api.core import ApiError
from app.config import settings
from app.services import embedding, llm, render, vectorstore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("app")

app = FastAPI(title=settings.APP_NAME, version=settings.VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8081", "http://127.0.0.1:8081",
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:3000", "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    rid = request.headers.get("X-Request-Id") or f"req-{uuid.uuid4().hex[:12]}"
    trace_id = request.headers.get("X-Trace-Id") or rid
    request.state.request_id = rid
    request.state.trace_id = trace_id
    response = await call_next(request)
    response.headers["X-Request-Id"] = rid
    response.headers["X-Trace-Id"] = trace_id
    return response


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status,
        content={
            "code": exc.code,
            "message": exc.message,
            "data": None,
            "requestId": getattr(request.state, "request_id", ""),
        },
    )


@app.exception_handler(llm.LLMNotConfigured)
async def llm_not_configured_handler(request: Request, exc: llm.LLMNotConfigured):
    return JSONResponse(
        status_code=503,
        content={
            "code": 50001,
            "message": str(exc),
            "data": None,
            "requestId": getattr(request.state, "request_id", ""),
        },
    )


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    logger.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500,
        content={
            "code": 50000,
            "message": f"服务内部错误：{exc}"[:300],
            "data": None,
            "requestId": getattr(request.state, "request_id", ""),
        },
    )


app.mount("/media", StaticFiles(directory=str(settings.MEDIA_DIR)), name="media")
app.mount("/uploads", StaticFiles(directory=str(settings.UPLOAD_DIR)), name="uploads")
app.include_router(api_router, prefix=settings.API_PREFIX)


@app.get("/api/health")
def health():
    ok_ffmpeg, ffmpeg_info = render.check_ffmpeg()
    milvus_ok = True
    milvus_err = ""
    try:
        vectorstore.ensure_collection()
    except Exception as exc:
        milvus_ok = False
        milvus_err = str(exc)[:150]
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "app": settings.APP_NAME,
            "version": settings.VERSION,
            "time": datetime.now().isoformat(),
            "db": settings.DB_NAME,
            "milvus": {"ok": milvus_ok, "uri": settings.MILVUS_URI, "error": milvus_err},
            "embedding": {"model": settings.EMBEDDING_MODEL_PATH, "dim": settings.EMBEDDING_DIM},
            "llm": {"configured": llm.is_configured(), "model": settings.LLM_MODEL},
            "vision": {
                "configured": settings.vision_configured,
                "model": settings.LLM_VISION_MODEL,
                "endpoint": settings.vision_base_url,
                "detail": (
                    ""
                    if settings.vision_configured
                    else "未配置视觉通道：填 LLM_VISION_MODEL + VISION_BASE_URL + VISION_API_KEY 后启用"
                ),
            },
            "ffmpeg": {"ok": ok_ffmpeg, "info": ffmpeg_info},
            "image": {
                "configured": settings.image_configured,
                "provider": settings.active_image_provider,
                "model": settings.active_image_model,
                "detail": (
                    "Google Flow 商业海报生成已就绪（支持每品 3 张差异化 3:4 商业海报）"
                    if settings.image_configured
                    else "未配置生图引擎：请确认 gflow CLI 或图像 API 配置后启用"
                ),
            },
            "video": (
                {
                    "mode": "model",
                    "provider": settings.active_video_provider,
                    "model": settings.active_video_model,
                    "endpoint": (
                        "flow.google.com (gflow CLI)"
                        if settings.active_video_provider == "google_flow"
                        else (
                            settings.dashscope_base_url
                            if settings.active_video_provider == "dashscope"
                            else (
                                settings.gemini_base_url
                                if settings.active_video_provider in {"google", "google_veo"}
                                else settings.video_base_url
                            )
                        )
                    ),
                    "detail": (
                        "出片主推 Google Flow（Omni 1.2 / Veo 3.1）生成 9:16 竖屏真人原生中文口播宣传片"
                    ),
                }
                if settings.video_configured
                else {
                    "mode": "synthetic",
                    "renderer": "ffmpeg",
                    "detail": (
                        "当前出片方式是「海报/商品图 + Ken Burns 运镜 + edge-tts 配音 + 字幕压印」的合成，"
                        "在 server/.env 填 VIDEO_MODEL（如 cogvideox-flash，免费）"
                        "与 VIDEO_API_KEY 后可切到模型出片。"
                    ),
                }
            ),
        },
        "requestId": "health",
    }


@app.on_event("startup")
def on_startup():
    logger.info("startup: %s v%s", settings.APP_NAME, settings.VERSION)
    try:
        from app.migrate import migrate

        done = migrate()
        if done:
            logger.info("schema migrated: %s", done)
    except Exception as exc:
        logger.warning("migrate skipped: %s", exc)
    try:
        vectorstore.ensure_collection()
        logger.info("milvus ready")
    except Exception as exc:
        logger.warning("milvus not ready: %s", exc)
    embedding.warmup()
