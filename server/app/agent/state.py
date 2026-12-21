"""Agent 编排层状态 Schema（TypedDict + Pydantic）。

设计原则（四层解耦中的状态契约）：
- 把输入上下文、路由控制态、结构化业务事实、合规输出明确分块；
- 节点函数只接收 State 并返回增量字典，与 LangGraph 编排引擎解耦，
  既可挂入 `StateGraph` 执行，也可在缺失依赖时按等价顺序执行。
"""
from __future__ import annotations

from typing import Annotated, Any, TypedDict

try:
    from langgraph.graph.message import add_messages
except Exception:  # noqa: BLE001
    def add_messages(left: list[Any], right: list[Any]) -> list[Any]:  # type: ignore[misc]
        return list(left) + list(right)


class CustomerAgentState(TypedDict, total=False):
    # 1) 输入与上下文
    conversation_id: str
    client_id: str
    question: str
    history: list[dict[str, Any]]
    session_summary: str

    # 2) 路由与控制态
    intent: str
    route: str
    wants_addr: bool
    wants_cancel: bool
    missing_order_no: str
    order_by: str
    addr_switch_note: str
    card_kind: str
    steps_trace: list[str]
    should_stop: bool

    # 3) 结构化业务事实与检索证据
    product_id: str
    product_title: str
    product_facts: str
    order_id: str
    order_status: str
    order_facts: str
    orders_note: str
    has_orders: bool
    rag_query: str
    rag_hits: list[dict[str, Any]]
    rag_top_score: float | None
    citations: list[dict[str, Any]]
    facts: str
    cache_hit: bool
    cache_similarity: float | None

    # 4) 最终输出与合规审计
    reply: str
    source: str
    generated: bool
    compliance_findings: list[dict[str, Any]]
    compliance_blocked: bool


class OpsAgentState(TypedDict, total=False):
    messages: Annotated[list[Any], add_messages]
    question: str
    product_id: str
    steps_count: int
    max_steps: int
    tools_used: list[str]
    answer: str
    source: str
    engine: str


class ApprovalFlowState(TypedDict, total=False):
    thread_id: str
    conversation_id: str
    order_id: str
    action: str
    reason: str
    amount: float
    risk_level: str
    approved: bool | None
    reviewer: str
    review_note: str
    status: str
    result_message: str
    steps_trace: list[str]
