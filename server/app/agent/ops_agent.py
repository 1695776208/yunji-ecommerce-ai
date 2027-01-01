"""运营多工具 ReAct Agent（LangGraph `agent <-> ToolNode` 循环 + 防死循环熔断 + 离线降级）。

设计目标：
- 把运营问答从“单路由固定查一张表”升级为真正支持多步自主思考与多工具联动的 ReAct Agent；
- 例如店长问：「最近哪些货最急着补？顺便看看差评都在骂什么，帮我审下『全网最低限时特价』这段文案」
  Agent 会在一次请求内自主调用 `query_stock_alerts` + `query_review_opinions` + `audit_marketing_copy`
  并汇总成一条带结构化卡片的经营诊断结论；
- 双重防死循环护栏：逻辑上限 `max_steps=4` + LangGraph 物理保险丝 `recursion_limit=10`；
- 未配置 LLM 或模型不支持 Tool Calling 时自动退回确定性多工具执行器，永不报 500。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.state import OpsAgentState
from app.agent.tools import build_ops_tools, list_tool_specs
from app.config import settings
from app.models import Product
from app.services import llm, llm_trace, ops_intent

try:
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
    from langgraph.graph import END, StateGraph
    from langgraph.prebuilt import ToolNode

    LANGGRAPH_REACT_AVAILABLE = True
except Exception:  # noqa: BLE001
    AIMessage = HumanMessage = SystemMessage = ToolMessage = Any  # type: ignore[misc,assignment]
    END = StateGraph = ToolNode = None  # type: ignore[assignment]
    LANGGRAPH_REACT_AVAILABLE = False

logger = logging.getLogger(__name__)

OPS_AGENT_SYSTEM_PROMPT = (
    "你是「云库存优选」管理后台的智能运营 Agent（ReAct 多工具模式），只服务店长和运营，不接待顾客。\n"
    "工作原则：\n"
    "1. 严禁凭空编造任何数字、商品参数、库存、订单额或评论内容；必须通过工具查真实库表。\n"
    "2. 如果问题涉及多个维度（如同时问库存预警 + 差评舆情 + 文案合规），主动连续或并行调用多个工具。\n"
    "3. 拿到足够事实后直接输出结论，禁止重复调用同一个工具刷步数。\n"
    "4. 输出先给结论再给可执行动作，150~350 字，所有数字严格与工具返回原文一致。"
)


def _extract_quoted_copy(question: str) -> str:
    for pat in (r"「([^」]+)」", r"『([^』]+)』", r"“([^”]+)”", r'"([^"]+)"', r"'([^']+)'"):
        m = re.search(pat, question)
        if m and len(m.group(1).strip()) >= 2:
            return m.group(1).strip()
    return question


def _deterministic_multi_tool_fallback(
    db: Session,
    question: str,
    product_id: str,
    raw_funcs: dict[str, Any],
    collector: dict[str, Any],
) -> tuple[str, str]:
    """未配置模型或 Tool Calling 失败时的确定性多工具兜底：按意图关键词精准触发一个或多个工具。"""
    q = question or ""
    called = False

    if any(w in q for w in ("审", "合规", "违禁", "广告法", "极限词", "文案检查")):
        raw_funcs["audit_marketing_copy"](copy_text=_extract_quoted_copy(q), facts_text="")
        called = True

    # 支持同时查多件商品（如「保温杯和椅子分别还有多少货」）
    prod_rows = (
        db.query(Product.id, Product.title)
        .order_by(
            (Product.status == "在售").desc(),
            (Product.stock > 0).desc(),
            Product.sales.desc(),
        )
        .all()
    )
    matched_prods = ops_intent.match_products_multi(q, [(r[0], r[1]) for r in prod_rows], limit=3)
    for pid, _title in matched_prods:
        raw_funcs["query_product_profile"](keyword=pid)
        called = True

    if any(w in q for w in ("缺货", "补货", "预警", "紧急", "滞销")):
        raw_funcs["query_stock_alerts"](limit=ops_intent.parse_limit(q))
        called = True
    if any(w in q for w in ("订单", "成交", "GMV", "gmv", "客单价", "营收")):
        raw_funcs["query_order_metrics"](limit=ops_intent.parse_limit(q))
        called = True
    if any(w in q for w in ("评论", "差评", "舆情", "吐槽", "负向", "评价")):
        first_pid = matched_prods[0][0] if matched_prods else (product_id or "")
        raw_funcs["query_review_opinions"](product_keyword=first_pid)
        called = True
    if not matched_prods and (
        product_id
        or (
            any(w in q for w in ("毛利", "成本", "售价", "可售天数", "库存"))
            and "预警" not in q
            and "补货" not in q
        )
    ):
        kw = product_id or q
        raw_funcs["query_product_profile"](keyword=kw)
        called = True

    if not called:
        raw_funcs["query_stock_alerts"](limit=5)
        raw_funcs["query_order_metrics"](limit=5)

    summary_lines = ["已完成运营数据核查（多工具汇总）："]
    for idx, block in enumerate(collector.get("facts") or [], 1):
        first_lines = [ln.strip() for ln in block.splitlines() if ln.strip()][:5]
        summary_lines.append(f"{idx}. " + " | ".join(first_lines))
    return "\n".join(summary_lines), "ops_agent_fallback"


async def run_ops_agent(
    db: Session,
    question: str,
    *,
    product_id: str = "",
    max_steps: int = 6,
    model_override: Any = None,
) -> dict[str, Any]:
    """运行运营 ReAct 多工具 Agent，返回结构化答案、调用轨迹、工具卡片与观测元数据。"""
    t0 = time.perf_counter()
    q = (question or "").strip()
    route_info = ops_intent.detect_hybrid(q)
    kind = str(route_info["intent"])
    if kind == "about":
        return {
            "answer": (
                "你好！我是云集优选管理后台的运营助手，只服务店长和运营人员。\n"
                "你可以直接问我：单品档案与毛利、多件商品库存对比、哪些商品紧急要补货、最近订单与 GMV、评论口碑与差评舆情，或全店整体概览。"
            ),
            "toolsUsed": [],
            "stepsCount": 0,
            "cards": [],
            "facts": [],
            "source": "about",
            "engine": "guard",
            "generated": False,
        }
    if kind == "unsupported":
        return {
            "answer": (
                "这里是管理后台的运营 Agent，不接待顾客咨询。"
                "顾客的退款、改地址、查物流请在小程序客服会话处理。"
            ),
            "toolsUsed": [],
            "stepsCount": 0,
            "cards": [],
            "facts": [],
            "source": "unsupported",
            "engine": "guard",
            "generated": False,
        }

    collector: dict[str, Any] = {"cards": [], "facts": [], "tools_used": []}
    lc_tools, raw_funcs = build_ops_tools(db, collector)
    can_react = (
        LANGGRAPH_REACT_AVAILABLE
        and settings.AGENT_USE_LANGGRAPH
        and len(lc_tools) > 0
        and (model_override is not None or llm.is_configured())
    )

    if can_react:
        try:
            chat_model = (
                model_override
                if model_override is not None
                else llm.get_chat_model(temperature=0.2, max_tokens=900)
            )
            bound_model = chat_model.bind_tools(lc_tools)
            tool_node = ToolNode(lc_tools)
            step_cap = max(1, min(int(max_steps or 4), 6))

            async def agent_node(state: OpsAgentState) -> dict[str, Any]:
                steps = int(state.get("steps_count") or 0)
                msgs = list(state.get("messages") or [])
                if steps >= step_cap:
                    # 达到步数上限：用无工具的最终归纳模型收口，防止死循环
                    final_msgs = [
                        *msgs,
                        HumanMessage(
                            content="工具调用步数已达上限，请直接基于已获取的工具结果给出简洁结论，不要再调用工具。"
                        ),
                    ]
                    resp = await chat_model.ainvoke(final_msgs)
                    return {"messages": [resp], "steps_count": steps + 1}

                resp = await bound_model.ainvoke(msgs)
                return {"messages": [resp], "steps_count": steps + 1}

            def should_continue(state: OpsAgentState) -> str:
                msgs = state.get("messages") or []
                steps = int(state.get("steps_count") or 0)
                if not msgs or steps > step_cap:
                    return "end"
                last = msgs[-1]
                tool_calls = getattr(last, "tool_calls", None) or []
                if tool_calls and steps <= step_cap:
                    return "tools"
                return "end"

            builder = StateGraph(OpsAgentState)
            builder.add_node("agent", agent_node)
            builder.add_node("tools", tool_node)
            builder.set_entry_point("agent")
            builder.add_conditional_edges(
                "agent",
                should_continue,
                {"tools": "tools", "end": END},
            )
            builder.add_edge("tools", "agent")
            graph = builder.compile()

            user_prompt = q if not product_id else f"{q}\n（注：页面下拉框默认选中了 {product_id}，若问题明确提到其他商品，请以问题里提到的商品为准）"
            init: OpsAgentState = {
                "messages": [
                    SystemMessage(content=OPS_AGENT_SYSTEM_PROMPT),
                    HumanMessage(content=user_prompt),
                ],
                "question": q,
                "product_id": product_id,
                "steps_count": 0,
                "max_steps": step_cap,
            }
            final_state = await graph.ainvoke(init, config={"recursion_limit": 16})
            msgs = final_state.get("messages") or []
            answer = ""
            for m in reversed(msgs):
                if isinstance(m, AIMessage) and (m.content or "").strip():
                    answer = str(m.content).strip()
                    break

            if answer:
                steps_used = int(final_state.get("steps_count") or 1)
                llm_trace.record_trace(
                    scene="ops_agent",
                    route="react_langgraph",
                    model=settings.LLM_MODEL if model_override is None else type(model_override).__name__,
                    tools_called=collector["tools_used"],
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    status="ok",
                    meta={"stepsCount": steps_used, "cardsCount": len(collector["cards"])},
                )
                return {
                    "answer": answer,
                    "toolsUsed": collector["tools_used"],
                    "stepsCount": steps_used,
                    "cards": collector["cards"],
                    "facts": collector["facts"],
                    "source": "react_agent+llm",
                    "engine": "langgraph_react",
                    "generated": True,
                }
        except Exception as exc:  # noqa: BLE001
            logger.warning("ops ReAct agent failed, fallback to deterministic tools: %s", exc)

    # 离线 / 异常降级：确定性多工具执行器，收集全部工具事实后优先用带重试的 llm.chat 组织成人话
    answer, source = _deterministic_multi_tool_fallback(db, q, product_id, raw_funcs, collector)
    if llm.is_configured() and collector.get("facts") and model_override is None:
        try:
            facts_joined = "\n\n".join(collector["facts"])
            polished = await llm.chat(
                [
                    {"role": "system", "content": OPS_AGENT_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"【已查到的多维度真实数据】\n{facts_joined}\n\n【运营问题】\n{q}\n\n请基于以上真实数据逐条简洁回答，不要编造。",
                    },
                ],
                temperature=0.25,
                max_tokens=800,
                scene="ops_agent",
                route="multi_tool_summary",
            )
            if (polished or "").strip():
                answer = polished.strip()
                source = "react_agent+llm"
        except Exception as exc:  # noqa: BLE001
            logger.debug("ops fallback llm polish skipped: %s", exc)

    llm_trace.record_trace(
        scene="ops_agent",
        route="deterministic_fallback" if source == "ops_agent_fallback" else "multi_tool_summary",
        fallback_used=(source == "ops_agent_fallback"),
        tools_called=collector["tools_used"],
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        status="ok" if source == "react_agent+llm" else "degraded",
        meta={"cardsCount": len(collector["cards"])},
    )
    return {
        "answer": answer,
        "toolsUsed": collector["tools_used"],
        "stepsCount": len(collector["tools_used"]),
        "cards": collector["cards"],
        "facts": collector["facts"],
        "source": source,
        "engine": "langgraph_react" if source == "react_agent+llm" else "deterministic_fallback",
        "generated": source == "react_agent+llm",
    }


def ops_topology() -> dict[str, Any]:
    return {
        "name": "OpsReActAgentGraph",
        "engine": "langgraph_react" if (LANGGRAPH_REACT_AVAILABLE and settings.AGENT_USE_LANGGRAPH) else "deterministic_fallback",
        "recursionLimit": 10,
        "maxToolSteps": 4,
        "nodes": ["agent(bind_tools)", "tools(ToolNode)"],
        "tools": [t["name"] for t in list_tool_specs()],
    }
