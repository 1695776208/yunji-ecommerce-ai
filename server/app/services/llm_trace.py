"""轻量 LLM / Agent 可观测性追踪器：内存环形缓冲 + 可选 JSONL 落盘。

设计定位（对应四层架构的横切观测能力）：
- 不强依赖外网 LangSmith（仍天然兼容 LANGCHAIN_TRACING_V2 环境变量）；
- 本地无网也能实时采集每次调用的 model / route / tools / cacheHit / fallback / tokens / latencyMs；
- 提供 P50 / P95 延迟、降级率、缓存命中率、合规拦截率聚合统计，供 `/api/agent/traces` 看板直接消费。
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

_MAX_EVENTS = 500
_LOCK = threading.Lock()
_EVENTS: deque[dict[str, Any]] = deque(maxlen=_MAX_EVENTS)
_PERSIST_PATH: Path = settings.DATA_DIR / "traces" / "llm_traces.jsonl"


def _load_persisted_traces() -> None:
    """进程启动时从持久化 JSONL 恢复近期真实调用轨迹，避免重启后观测看板空白。"""
    if not _PERSIST_PATH.exists():
        return
    try:
        lines = _PERSIST_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()
        loaded: list[dict[str, Any]] = []
        for raw in lines[-_MAX_EVENTS:]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict) and obj.get("traceId"):
                    loaded.append(obj)
            except json.JSONDecodeError:
                continue
        with _LOCK:
            _EVENTS.clear()
            _EVENTS.extend(loaded[-_MAX_EVENTS:])
    except Exception as exc:  # noqa: BLE001
        logger.debug("trace load skipped: %s", exc)


_load_persisted_traces()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round((pct / 100.0) * (len(ordered) - 1)))
    idx = max(0, min(len(ordered) - 1, idx))
    return round(ordered[idx], 2)


def record_trace(
    *,
    scene: str,
    route: str = "",
    model: str = "",
    fallback_used: bool = False,
    tools_called: list[str] | None = None,
    rag_top_score: float | None = None,
    cache_hit: bool = False,
    blocked: bool = False,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    latency_ms: float = 0.0,
    status: str = "ok",
    error: str = "",
    meta: dict[str, Any] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """写入一条结构化追踪记录。线程安全，落盘失败不影响主流程。"""
    p_tok = max(0, int(prompt_tokens or 0))
    c_tok = max(0, int(completion_tokens or 0))
    event: dict[str, Any] = {
        "traceId": f"tr-{uuid.uuid4().hex[:12]}",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scene": scene or "unknown",
        "route": route or "",
        "model": model or "",
        "fallbackUsed": bool(fallback_used),
        "toolsCalled": list(tools_called or []),
        "ragTopScore": round(float(rag_top_score), 4) if rag_top_score is not None else None,
        "cacheHit": bool(cache_hit),
        "blocked": bool(blocked),
        "promptTokens": p_tok,
        "completionTokens": c_tok,
        "totalTokens": p_tok + c_tok,
        "latencyMs": round(max(0.0, float(latency_ms or 0.0)), 2),
        "status": status or "ok",
        "error": (error or "")[:240],
        "meta": dict(meta or {}),
    }
    with _LOCK:
        _EVENTS.append(event)

    if persist:
        try:
            _PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
            with _PERSIST_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001  追踪落盘不得阻断主业务
            logger.debug("trace persist skipped: %s", exc)
    return event


def recent_traces(limit: int = 50, scene: str = "") -> list[dict[str, Any]]:
    """返回最近 N 条追踪（按时间倒序）。"""
    cap = max(1, min(int(limit or 50), _MAX_EVENTS))
    with _LOCK:
        items = list(_EVENTS)
    if scene:
        items = [e for e in items if e.get("scene") == scene]
    return list(reversed(items[-cap:]))


def summary_metrics(scene: str = "") -> dict[str, Any]:
    """汇总延迟分位、Token 消耗、降级率、缓存命中率、合规拦截率与路由分布。"""
    with _LOCK:
        items = list(_EVENTS)
    if scene:
        items = [e for e in items if e.get("scene") == scene]

    n = len(items)
    if n == 0:
        return {
            "count": 0,
            "errorRate": 0.0,
            "fallbackRate": 0.0,
            "cacheHitRate": 0.0,
            "blockRate": 0.0,
            "p50LatencyMs": 0.0,
            "p95LatencyMs": 0.0,
            "avgLatencyMs": 0.0,
            "totalPromptTokens": 0,
            "totalCompletionTokens": 0,
            "totalTokens": 0,
            "byScene": {},
            "byRoute": {},
            "byModel": {},
        }

    latencies = [float(e.get("latencyMs") or 0.0) for e in items]
    errors = sum(1 for e in items if e.get("status") == "error")
    fallbacks = sum(1 for e in items if e.get("fallbackUsed"))
    caches = sum(1 for e in items if e.get("cacheHit"))
    blocks = sum(1 for e in items if e.get("blocked"))
    p_tok = sum(int(e.get("promptTokens") or 0) for e in items)
    c_tok = sum(int(e.get("completionTokens") or 0) for e in items)

    return {
        "count": n,
        "errorRate": round(errors / n, 4),
        "fallbackRate": round(fallbacks / n, 4),
        "cacheHitRate": round(caches / n, 4),
        "blockRate": round(blocks / n, 4),
        "p50LatencyMs": _percentile(latencies, 50),
        "p95LatencyMs": _percentile(latencies, 95),
        "avgLatencyMs": round(sum(latencies) / n, 2),
        "totalPromptTokens": p_tok,
        "totalCompletionTokens": c_tok,
        "totalTokens": p_tok + c_tok,
        "byScene": dict(Counter(e.get("scene") or "unknown" for e in items)),
        "byRoute": dict(Counter(e.get("route") for e in items if e.get("route"))),
        "byModel": dict(Counter(e.get("model") for e in items if e.get("model"))),
    }


def clear_traces() -> None:
    """清空内存与本地持久化的追踪缓冲（供单测与演示重置使用）。"""
    with _LOCK:
        _EVENTS.clear()
    try:
        if _PERSIST_PATH.exists():
            _PERSIST_PATH.unlink()
    except OSError:
        pass
