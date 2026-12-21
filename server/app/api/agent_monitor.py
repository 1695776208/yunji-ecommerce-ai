"""Agent 编排拓扑、可观测性监控与人工审批断点恢复接口（P2 观测层 + HITL）。

提供三个高价值生产接口：
- `GET  /api/agent/topology`        ：查看四层架构实时运行状态（LangGraph 拓扑、熔断器、精排、语义缓存、记忆、工具清单）
- `GET  /api/agent/traces`          ：查看最近调用轨迹与 P50/P95 延迟、缓存命中率、降级率、合规拦截率、Token 统计
- `POST /api/agent/approval/start`  ：触发高风险操作 LangGraph `interrupt()` 断点挂起
- `POST /api/agent/approval/resume` ：人工审批通过/驳回后通过 `Command(resume=...)` 从 Checkpointer 恢复执行
"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.agent import (
    approval_topology,
    customer_topology,
    list_tool_specs,
    ops_topology,
    resume_approval_flow,
    start_approval_flow,
)
from app.api.core import ApiError, ok
from app.config import settings
from app.services import llm, llm_trace, memory, reranker, semantic_cache

router = APIRouter(prefix="/agent", tags=["Agent可观测与编排"])


class ApprovalStartIn(BaseModel):
    orderId: str = Field(..., min_length=1, max_length=64)
    action: str = Field(..., min_length=1, max_length=64, description="refund / force_address_change / bulk_restock / query 等")
    reason: str = Field(default="", max_length=240)
    amount: float = Field(default=0.0, ge=0.0)
    conversationId: str = Field(default="", max_length=64)
    threadId: str = Field(default="", max_length=64)


class ApprovalResumeIn(BaseModel):
    threadId: str = Field(..., min_length=1, max_length=64)
    approved: bool = Field(...)
    reviewer: str = Field(default="值班主管", max_length=32)
    note: str = Field(default="", max_length=240)


@router.get("/topology")
def agent_topology(request: Request):
    """返回四层解耦架构实时运行视图。"""
    return ok(
        {
            "architecture": "4-layer-decoupled (Model / Capability / Orchestration / Application)",
            "modelGateway": {
                "engine": "langchain" if llm.LANGCHAIN_AVAILABLE else "httpx",
                "configured": llm.is_configured(),
                "primaryModel": settings.LLM_MODEL,
                "fallbackConfigured": settings.llm_fallback_configured,
                "fallbackModel": settings.LLM_FALLBACK_MODEL,
                "maxRetries": settings.LLM_MAX_RETRIES,
                "circuitBreaker": llm.circuit_breaker_status(),
            },
            "capabilities": {
                "reranker": reranker.status(),
                "semanticCache": semantic_cache.stats(),
                "memory": memory.stats(),
                "opsTools": list_tool_specs(),
            },
            "orchestration": {
                "customerGraph": customer_topology(),
                "opsReActGraph": ops_topology(),
                "approvalGraph": approval_topology(),
            },
        },
        request,
    )


@router.get("/traces")
def agent_traces(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    scene: str = Query(""),
):
    """返回聚合指标（P50/P95 延迟、缓存命中率、降级率、拦截率、Token）与最近轨迹明细。"""
    return ok(
        {
            "summary": llm_trace.summary_metrics(scene=scene),
            "traces": llm_trace.recent_traces(limit=limit, scene=scene),
        },
        request,
    )


@router.post("/traces/clear")
def clear_agent_traces(request: Request):
    llm_trace.clear_traces()
    return ok({"cleared": True}, request)


@router.post("/approval/start")
def approval_start(payload: ApprovalStartIn, request: Request):
    """启动高风险操作人工审批图（LangGraph Checkpointer + `interrupt()`）。"""
    try:
        res = start_approval_flow(
            order_id=payload.orderId,
            action=payload.action,
            reason=payload.reason,
            amount=payload.amount,
            conversation_id=payload.conversationId,
            thread_id=payload.threadId,
        )
        return ok(res, request)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"审批流启动失败：{exc}", 50020, 500) from exc


@router.post("/approval/resume")
def approval_resume(payload: ApprovalResumeIn, request: Request):
    """人工审核后从 Checkpointer 断点恢复执行（`Command(resume=...)`）。"""
    try:
        res = resume_approval_flow(
            thread_id=payload.threadId,
            approved=payload.approved,
            reviewer=payload.reviewer,
            note=payload.note,
        )
        return ok(res, request)
    except KeyError as exc:
        raise ApiError(str(exc), 40420, 404) from exc
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"审批流恢复失败：{exc}", 50021, 500) from exc
