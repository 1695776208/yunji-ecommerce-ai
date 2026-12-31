"""独立 AI 编排与媒体微服务入口（biz-service ↔ ai-service 微服务解耦形态）。

生产多服务部署时（见 `deploy/docker-compose.microservices.yml`）：
  - `biz-service`（端口 3000）：守住商品、订单、支付、购物车、小程序橱窗与 MySQL 强一致写库；
  - `ai-service`（端口 3001，本模块）：独立承载 LangGraph 客服/运营/审批 Agent、RAG 检索、
    AI 海报与 AI 视频生成任务队列，独立扩缩容不拖死交易主站；
  - 跨服务通信规范：单例 `httpx` 连接池 + `X-Trace-Id` 全链路透传 + `X-Internal-Secret` 内网鉴权
    + `Idempotency-Key` 写操作幂等防重。
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import agent_monitor, chat, content, knowledge, ops, posters, storyboards, videos
from app.api.core import ApiError
from app.config import settings
from app.services import task_queue

logger = logging.getLogger("ai_microservice")

ai_app = FastAPI(title="云集优选 · AI Agent & 媒体编排微服务", version=settings.VERSION)


@ai_app.middleware("http")
async def trace_and_internal_auth_middleware(request: Request, call_next):
    rid = request.headers.get("X-Request-Id") or f"ai-{uuid.uuid4().hex[:12]}"
    trace_id = request.headers.get("X-Trace-Id") or rid
    request.state.request_id = rid
    request.state.trace_id = trace_id

    # 若配置了 INTERNAL_SERVICE_SECRET，对非健康检查内部路由强制校验服务间签名头
    secret = (getattr(settings, "INTERNAL_SERVICE_SECRET", "") or "").strip()
    if secret and not request.url.path.endswith("/health"):
        if request.headers.get("X-Internal-Secret", "") != secret:
            return JSONResponse(
                status_code=401,
                content={"code": 40190, "message": "内部微服务鉴权失败", "data": None, "requestId": rid},
            )

    response = await call_next(request)
    response.headers["X-Request-Id"] = rid
    response.headers["X-Trace-Id"] = trace_id
    response.headers["X-Service-Role"] = "ai-media-service"
    return response


@ai_app.exception_handler(ApiError)
async def _api_err(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status,
        content={
            "code": exc.code,
            "message": exc.message,
            "data": None,
            "requestId": getattr(request.state, "request_id", ""),
        },
    )


for _router in (
    knowledge.router,
    content.router,
    posters.router,
    storyboards.router,
    videos.router,
    chat.router,
    ops.router,
    agent_monitor.router,
):
    ai_app.include_router(_router, prefix=settings.API_PREFIX)


class BizServiceClient:
    """AI 微服务调用业务底座（Java / FastAPI biz-service）的标准 HTTP 客户端（连接池复用 + Trace 透传）。"""

    def __init__(self, base_url: str | None = None, timeout: float = 5.0) -> None:
        self.base_url = (base_url or getattr(settings, "BIZ_SERVICE_URL", "http://127.0.0.1:3000")).rstrip("/")
        self._client = httpx.Client(timeout=timeout)

    def _headers(self, trace_id: str = "", idempotency_key: str = "") -> dict[str, str]:
        hdrs: dict[str, str] = {"X-Trace-Id": trace_id or f"tr-{uuid.uuid4().hex[:12]}"}
        secret = (getattr(settings, "INTERNAL_SERVICE_SECRET", "") or "").strip()
        if secret:
            hdrs["X-Internal-Secret"] = secret
        if idempotency_key:
            hdrs["Idempotency-Key"] = idempotency_key
        return hdrs

    def get_product(self, product_id: str, trace_id: str = "") -> dict[str, Any]:
        resp = self._client.get(
            f"{self.base_url}/api/products/{product_id}",
            headers=self._headers(trace_id=trace_id),
        )
        resp.raise_for_status()
        return resp.json().get("data") or {}

    def publish_showcase(self, payload: dict[str, Any], trace_id: str = "", idempotency_key: str = "") -> dict[str, Any]:
        resp = self._client.post(
            f"{self.base_url}/api/showcase/publish",
            json=payload,
            headers=self._headers(trace_id=trace_id, idempotency_key=idempotency_key),
        )
        resp.raise_for_status()
        return resp.json().get("data") or {}


@ai_app.get("/api/health")
def ai_health():
    return {
        "code": 0,
        "message": "ok",
        "data": {
            "service": "ai-media-service",
            "version": settings.VERSION,
            "time": datetime.now().isoformat(),
            "queueBackend": task_queue.task_queue.backend(),
            "bizServiceUrl": getattr(settings, "BIZ_SERVICE_URL", "http://127.0.0.1:3000"),
        },
        "requestId": "ai-health",
    }
