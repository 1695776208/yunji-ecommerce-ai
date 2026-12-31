"""高风险写操作人工审批工作流（LangGraph Checkpointer + `interrupt` 断点暂停/恢复）。

落地场景（解决 Agent 写操作安全红线）：
- 当客服/运营 Agent 触发高风险写操作（如：退款、大额改价、批量补货下单、强行改地址）时，
  图执行在 `human_approval` 节点主动触发 LangGraph `interrupt(...)` 并通过 Checkpointer
  持久化当前状态快照；
- 人工审核员确认「同意 / 拒绝」后，调用 `resume_approval_flow(thread_id, approved=...)`，
  图通过 `Command(resume=...)` 从断点精确恢复并继续走到 `execute_or_reject` 终态。
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from app.agent.state import ApprovalFlowState
from app.config import BASE_DIR, settings
from app.services import llm_trace

try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, StateGraph
    from langgraph.types import Command, interrupt

    LANGGRAPH_INTERRUPT_AVAILABLE = True
except Exception:  # noqa: BLE001
    MemorySaver = END = StateGraph = Command = interrupt = None  # type: ignore[assignment]
    LANGGRAPH_INTERRUPT_AVAILABLE = False

try:
    from langgraph.checkpoint.sqlite import SqliteSaver  # type: ignore
except Exception:  # noqa: BLE001
    SqliteSaver = None  # type: ignore[assignment]


HIGH_RISK_ACTIONS = {"refund", "force_address_change", "bulk_restock", "price_override"}
HIGH_RISK_AMOUNT_THRESHOLD = 100.0


def _assess_risk(state: ApprovalFlowState) -> dict[str, Any]:
    action = (state.get("action") or "").strip().lower()
    amount = float(state.get("amount") or 0.0)
    is_high = action in HIGH_RISK_ACTIONS or amount >= HIGH_RISK_AMOUNT_THRESHOLD
    level = "high" if is_high else "low"
    trace = list(state.get("steps_trace") or [])
    trace.append(f"assess_risk:{level}")
    return {"risk_level": level, "steps_trace": trace}


def _human_approval(state: ApprovalFlowState) -> dict[str, Any]:
    """真正调用 LangGraph `interrupt()` 挂起图执行，等待人工审核回传决策。"""
    payload = {
        "orderId": state.get("order_id", ""),
        "action": state.get("action", ""),
        "amount": float(state.get("amount") or 0.0),
        "reason": state.get("reason", ""),
        "riskLevel": state.get("risk_level", "high"),
        "prompt": (
            f"高风险操作「{state.get('action', '')}」（订单 {state.get('order_id', '')}，"
            f"涉及金额 {float(state.get('amount') or 0.0):g} 元）需要人工坐席审批确认。"
        ),
    }
    decision = interrupt(payload)
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    reviewer = str(decision.get("reviewer") or "值班主管") if isinstance(decision, dict) else "值班主管"
    note = str(decision.get("note") or "") if isinstance(decision, dict) else ""
    trace = list(state.get("steps_trace") or [])
    trace.append(f"human_approval:{'approved' if approved else 'rejected'}")
    return {
        "approved": approved,
        "reviewer": reviewer,
        "review_note": note,
        "steps_trace": trace,
    }


def _execute_or_reject(state: ApprovalFlowState) -> dict[str, Any]:
    trace = list(state.get("steps_trace") or [])
    risk = state.get("risk_level", "low")
    approved = state.get("approved")
    order_id = state.get("order_id", "")
    action = state.get("action", "")

    if risk == "low":
        trace.append("auto_executed")
        return {
            "status": "executed",
            "approved": True,
            "result_message": f"低风险操作「{action}」（订单 {order_id}）已自动放行执行。",
            "steps_trace": trace,
        }

    if approved:
        reviewer = state.get("reviewer") or "值班主管"
        note = state.get("review_note") or ""
        trace.append("executed_after_approval")
        return {
            "status": "executed",
            "result_message": (
                f"审核员「{reviewer}」已批准操作「{action}」（订单 {order_id}），"
                f"流程已从断点恢复并执行完成。{('备注：' + note) if note else ''}"
            ).strip(),
            "steps_trace": trace,
        }

    reviewer = state.get("reviewer") or "值班主管"
    note = state.get("review_note") or "未通过风控核验"
    trace.append("rejected_by_human")
    return {
        "status": "rejected",
        "result_message": (
            f"审核员「{reviewer}」已驳回高风险操作「{action}」（订单 {order_id}），"
            f"原因：{note}。未对订单或资金产生变更。"
        ),
        "steps_trace": trace,
    }


def _route_after_risk(state: ApprovalFlowState) -> str:
    return "human_approval" if state.get("risk_level") == "high" else "execute_or_reject"


_CKPT_PATH: Path = BASE_DIR / "data" / "approval_checkpoints.db"
_CKPT_CONN: sqlite3.Connection | None = None
_CHECKPOINTER: Any = None
_CHECKPOINTER_BACKEND: str = "uninitialized"
_COMPILED_GRAPH: Any = None


def _build_checkpointer() -> Any:
    global _CKPT_CONN, _CHECKPOINTER, _CHECKPOINTER_BACKEND
    if _CHECKPOINTER is not None:
        return _CHECKPOINTER
    if not LANGGRAPH_INTERRUPT_AVAILABLE:
        return None
    if SqliteSaver is not None:
        _CKPT_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(_CKPT_PATH), check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        saver = SqliteSaver(conn)
        saver.setup()
        _CKPT_CONN = conn
        _CHECKPOINTER = saver
        _CHECKPOINTER_BACKEND = "sqlite_wal"
        return _CHECKPOINTER
    _CHECKPOINTER = MemorySaver()
    _CHECKPOINTER_BACKEND = "memory"
    return _CHECKPOINTER


def reconfigure_checkpointer(db_path: str | Path) -> None:
    """Switch checkpoint SQLite path (for isolated restart-recovery tests)."""
    global _CKPT_PATH
    reset_graph_for_restart_test()
    _CKPT_PATH = Path(db_path)


def reset_graph_for_restart_test() -> None:
    """Close SQLite connection & drop compiled graph in RAM to simulate a full process restart."""
    global _CKPT_CONN, _CHECKPOINTER, _COMPILED_GRAPH, _CHECKPOINTER_BACKEND
    if _CKPT_CONN is not None:
        try:
            _CKPT_CONN.close()
        except Exception:  # noqa: BLE001
            pass
        _CKPT_CONN = None
    _CHECKPOINTER = None
    _COMPILED_GRAPH = None
    _CHECKPOINTER_BACKEND = "uninitialized"


def checkpointer_status() -> dict[str, Any]:
    _build_checkpointer()
    return {
        "persistent": _CHECKPOINTER_BACKEND != "memory",
        "backend": _CHECKPOINTER_BACKEND,
        "location": str(_CKPT_PATH) if _CHECKPOINTER_BACKEND == "sqlite_wal" else "memory",
    }


def _get_graph():
    global _COMPILED_GRAPH
    if _COMPILED_GRAPH is not None:
        return _COMPILED_GRAPH
    if not LANGGRAPH_INTERRUPT_AVAILABLE:
        return None
    ckpt = _build_checkpointer()
    builder = StateGraph(ApprovalFlowState)
    builder.add_node("assess_risk", _assess_risk)
    builder.add_node("human_approval", _human_approval)
    builder.add_node("execute_or_reject", _execute_or_reject)
    builder.set_entry_point("assess_risk")
    builder.add_conditional_edges(
        "assess_risk",
        _route_after_risk,
        {
            "human_approval": "human_approval",
            "execute_or_reject": "execute_or_reject",
        },
    )
    builder.add_edge("human_approval", "execute_or_reject")
    builder.add_edge("execute_or_reject", END)
    _COMPILED_GRAPH = builder.compile(checkpointer=ckpt)
    return _COMPILED_GRAPH


def start_approval_flow(
    *,
    order_id: str,
    action: str,
    reason: str = "",
    amount: float = 0.0,
    conversation_id: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    """启动高风险操作审批图；若判定为高风险则在 `interrupt` 处暂停并返回 checkpoint 句柄。"""
    t0 = time.perf_counter()
    tid = thread_id.strip() or f"appr-{uuid.uuid4().hex[:10]}"
    graph = _get_graph()
    if graph is None:
        raise RuntimeError("当前环境未安装 langgraph，无法运行 Checkpointer + interrupt 审批图")

    init_state: ApprovalFlowState = {
        "thread_id": tid,
        "conversation_id": conversation_id,
        "order_id": order_id,
        "action": action,
        "reason": reason,
        "amount": float(amount or 0.0),
        "steps_trace": [],
    }
    config = {"configurable": {"thread_id": tid}, "recursion_limit": 8}
    result = graph.invoke(init_state, config=config)

    interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
    if interrupts:
        first = interrupts[0]
        interrupt_val = getattr(first, "value", first)
        llm_trace.record_trace(
            scene="approval_graph",
            route=f"interrupt:{action}",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            status="interrupted",
            meta={"threadId": tid, "orderId": order_id, "amount": amount},
        )
        return {
            "threadId": tid,
            "status": "interrupted",
            "checkpointSaved": True,
            "riskLevel": result.get("risk_level", "high"),
            "interruptPayload": interrupt_val,
            "stepsTrace": result.get("steps_trace", []),
        }

    llm_trace.record_trace(
        scene="approval_graph",
        route=f"auto:{action}",
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        status="ok",
        meta={"threadId": tid, "orderId": order_id},
    )
    return {
        "threadId": tid,
        "status": result.get("status", "executed"),
        "checkpointSaved": True,
        "riskLevel": result.get("risk_level", "low"),
        "approved": result.get("approved", True),
        "resultMessage": result.get("result_message", ""),
        "stepsTrace": result.get("steps_trace", []),
    }


def resume_approval_flow(
    *,
    thread_id: str,
    approved: bool,
    reviewer: str = "值班主管",
    note: str = "",
) -> dict[str, Any]:
    """用 `Command(resume=...)` 从 Checkpointer 断点恢复审批图执行。"""
    t0 = time.perf_counter()
    graph = _get_graph()
    if graph is None:
        raise RuntimeError("当前环境未安装 langgraph，无法恢复审批图")

    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 8}
    snapshot = graph.get_state(config)
    if not snapshot or not snapshot.values:
        raise KeyError(f"未找到审批会话断点：{thread_id}")

    result = graph.invoke(
        Command(resume={"approved": bool(approved), "reviewer": reviewer, "note": note}),
        config=config,
    )
    llm_trace.record_trace(
        scene="approval_graph",
        route=f"resume:{'approved' if approved else 'rejected'}",
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        status="ok",
        meta={"threadId": thread_id, "reviewer": reviewer},
    )
    return {
        "threadId": thread_id,
        "status": result.get("status", ""),
        "riskLevel": result.get("risk_level", "high"),
        "approved": result.get("approved"),
        "reviewer": result.get("reviewer", reviewer),
        "reviewNote": result.get("review_note", note),
        "resultMessage": result.get("result_message", ""),
        "stepsTrace": result.get("steps_trace", []),
    }


def approval_topology() -> dict[str, Any]:
    ckpt = _build_checkpointer()
    return {
        "name": "HighRiskApprovalGraph",
        "engine": "langgraph" if LANGGRAPH_INTERRUPT_AVAILABLE else "unavailable",
        "checkpointer": type(ckpt).__name__ if ckpt is not None else "none",
        "persistent": _CHECKPOINTER_BACKEND != "memory" and ckpt is not None,
        "backend": _CHECKPOINTER_BACKEND,
        "nodes": ["assess_risk", "human_approval(interrupt)", "execute_or_reject"],
        "highRiskActions": sorted(HIGH_RISK_ACTIONS),
        "highRiskAmountThreshold": HIGH_RISK_AMOUNT_THRESHOLD,
    }
