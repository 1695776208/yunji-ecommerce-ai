"""分层对话记忆管理（Layered Memory）：滑动窗口（最近 N 条原话）+ 历史摘要压缩。

设计目标（防长对话 Context Rot 与 Token 膨胀）：
- 短对话（<= `CHAT_RECENT_WINDOW` 条）：直接保留最近原话，不产生多余摘要开销；
- 长对话（> `CHAT_RECENT_WINDOW` 条）：把窗口之前的早期消息压缩成 ≤240 字结构化摘要，
  保留提及过的商品名、订单号、核心诉求与价格/规格约束；
- 摘要按 `(conversation_id, older_count)` 缓存，避免每轮重复调用摘要模型；
- 在线配置 LLM 时可用低温模型生成语义摘要；未配置或异常时自动降级为确定性提取摘要。
"""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from typing import Any

from app.config import settings
from app.services import llm

logger = logging.getLogger(__name__)

_MAX_SESSIONS = 256
_LOCK = threading.Lock()
_SUMMARY_CACHE: OrderedDict[str, tuple[int, str]] = OrderedDict()

_ORDER_NO_RE = re.compile(r"\b[oO]-[0-9a-zA-Z]{6,20}\b")
_PRICE_RE = re.compile(r"\d+(?:\.\d+)?\s*元")


def _extractive_summary(older_messages: list[dict[str, Any]], max_chars: int = 240) -> str:
    """确定性兜底摘要：零模型开销，保留历史中的订单号、价格与最近几条顾客关键诉求。"""
    if not older_messages:
        return ""
    user_lines = [
        str(m.get("content") or "").strip().replace("\n", " ")
        for m in older_messages
        if m.get("role") == "user" and str(m.get("content") or "").strip()
    ]
    all_text = " ".join(str(m.get("content") or "") for m in older_messages)
    orders = list(dict.fromkeys(_ORDER_NO_RE.findall(all_text)))[:3]
    prices = list(dict.fromkeys(_PRICE_RE.findall(all_text)))[:3]

    parts: list[str] = [f"前序共 {len(older_messages)} 条历史消息"]
    if orders:
        parts.append("涉及订单：" + "、".join(orders))
    if prices:
        parts.append("提及价格：" + "、".join(prices))
    if user_lines:
        snippets = [line[:32] for line in user_lines[-3:]]
        parts.append("顾客此前关注：" + "；".join(snippets))

    summary = "；".join(parts)
    return summary[:max_chars]


async def build_memory_context(
    conversation_id: str,
    all_messages: list[dict[str, Any]],
    *,
    recent_window: int | None = None,
    use_llm: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    """把完整会话历史切分为 `(session_summary, recent_messages)`。"""
    window = settings.CHAT_RECENT_WINDOW if recent_window is None else max(2, int(recent_window))
    if len(all_messages) <= window:
        return "", list(all_messages)

    older = all_messages[:-window]
    recent = list(all_messages[-window:])
    older_count = len(older)

    with _LOCK:
        cached = _SUMMARY_CACHE.get(conversation_id)
        if cached and cached[0] == older_count:
            _SUMMARY_CACHE.move_to_end(conversation_id)
            return cached[1], recent

    summary = ""
    if use_llm and llm.is_configured():
        transcript = "\n".join(
            f"{'顾客' if m.get('role') == 'user' else '客服'}：{str(m.get('content') or '')[:120]}"
            for m in older[-12:]
        )
        try:
            summary = (
                await llm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "你是电商客服上下文压缩器。把下面早期对话压缩为不超过 120 字的中文摘要，"
                                "必须原样保留商品名称、订单号、核心诉求与已确认的事实，不要编造信息。"
                            ),
                        },
                        {"role": "user", "content": transcript},
                    ],
                    temperature=0.1,
                    max_tokens=180,
                    scene="memory_summary",
                    route="summary",
                    max_retries=0,
                )
            ).strip()[:240]
        except Exception as exc:  # noqa: BLE001
            logger.debug("LLM memory summary fallback to extractive: %s", exc)
            summary = ""

    if not summary:
        summary = _extractive_summary(older)

    with _LOCK:
        _SUMMARY_CACHE[conversation_id] = (older_count, summary)
        _SUMMARY_CACHE.move_to_end(conversation_id)
        while len(_SUMMARY_CACHE) > _MAX_SESSIONS:
            _SUMMARY_CACHE.popitem(last=False)

    return summary, recent


def clear_summary(conversation_id: str | None = None) -> None:
    with _LOCK:
        if conversation_id is None:
            _SUMMARY_CACHE.clear()
        else:
            _SUMMARY_CACHE.pop(conversation_id, None)


def stats() -> dict[str, Any]:
    with _LOCK:
        return {
            "recentWindow": settings.CHAT_RECENT_WINDOW,
            "summaryTrigger": settings.CHAT_SUMMARY_TRIGGER,
            "cachedSessions": len(_SUMMARY_CACHE),
        }
