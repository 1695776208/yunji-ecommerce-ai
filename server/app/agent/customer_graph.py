"""客服多轮对话编排层（LangGraph StateGraph + Checkpointer + 合规后检 + 等价顺序降级）。

四层解耦中的「编排层」：
- 图节点全部为只依赖 State 与运行时依赖注入的纯函数，不把业务逻辑焊死在 API 路由里；
- 节点流转：
  `route_intent` ─┬─▶ `direct_rule`（闲聊/缺单号/改地址/取消/澄清，早停零模型开销）──▶ END
                  ├─▶ `rag_retrieve`（语义缓存检查 → 向量+bigram混合检索+可选精排）
                  │     ├─ 命中缓存（sim>=0.95）──▶ END
                  │     ├─ 检索为空 ──▶ `refusal_reply`（早停拒答防幻觉）──▶ END
                  │     └─ 有证据 ──▶ `generate_reply` ──▶ `compliance_post_check` ──▶ END
                  └─▶ `generate_reply`（DB事实/订单政策 + 分层记忆摘要 + ChatPromptTemplate隔离）
                        ──▶ `compliance_post_check`（广告法极限词 & 价格出处硬拦截）──▶ END
- 物理保险丝：`recursion_limit=12` + `MemorySaver` Checkpointer（按 `conversation_id` 存快照）；
- 缺失 `langgraph` 或关闭 `AGENT_USE_LANGGRAPH` 时自动退化为等价顺序执行器，不重复写业务代码。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.agent.state import CustomerAgentState
from app.config import settings
from app.models import Order, Product
from app.services import embedding, intent, llm, llm_trace, memory, order_card, rag, semantic_cache, validator, vectorstore
from app.services import conversation as conv_mod

try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, StateGraph

    LANGGRAPH_AVAILABLE = True
except Exception:  # noqa: BLE001
    MemorySaver = END = StateGraph = None  # type: ignore[assignment]
    LANGGRAPH_AVAILABLE = False

logger = logging.getLogger(__name__)

_CUSTOMER_CHECKPOINTER = MemorySaver() if LANGGRAPH_AVAILABLE else None


@dataclass
class CustomerRuntime:
    """每次请求的运行时上下文（ORM 对象与可替换回调，不放进 Checkpointer 序列化状态）。"""

    db: Session
    product: Product | None
    order: Order | None
    my_order_list: list[Order]
    system_prompt: str
    policy_map: dict[str, dict[str, str]]
    social_reply_fn: Callable[[str], str]
    clarify_reply_fn: Callable[[Session, str], str]
    answer_from_db_fn: Callable[[str, Product], str]
    answer_policy_fn: Callable[[str, Order | None], str]
    fallback_reply_fn: Callable[[list[dict]], str]
    product_facts_fn: Callable[[Product], str]
    orders_note_fn: Callable[[list[Order], Order | None, str], str]
    extra_products: list[Product] = field(default_factory=list)
    all_intents: list[str] = field(default_factory=list)
    query_vec: list[float] | None = None


def _trace_step(state: CustomerAgentState, label: str) -> list[str]:
    steps = list(state.get("steps_trace") or [])
    steps.append(label)
    return steps


def _check_reply_compliance(reply: str, facts: str) -> tuple[bool, list[dict[str, Any]]]:
    """对 AI 生成的客服回复做轻量硬合规后检：广告法极限词 + 价格与权威事实一致。"""
    findings: list[dict[str, Any]] = []
    text = (reply or "").strip()
    if not text:
        return False, findings

    m = validator.LIMIT_RE.search(text)
    if m:
        findings.append(
            {
                "level": "block",
                "where": "ai_reply",
                "problem": f"客服回复含广告法极限词「{m.group(0)}」",
                "fix": "去除极限词或回落事实兜底模板",
            }
        )

    fact_prices = {round(v, 2) for v in validator._extract_prices(facts or "")}
    reply_prices = [round(v, 2) for v in validator._extract_prices(text)]
    if reply_prices and fact_prices:
        for p in reply_prices:
            if p not in fact_prices:
                findings.append(
                    {
                        "level": "block",
                        "where": "ai_reply",
                        "problem": f"客服回复报价 {p} 元与权威事实价格 {sorted(fact_prices)} 不一致",
                        "fix": "退回数据库/政策事实兜底，防止错价承诺",
                    }
                )
    return any(f["level"] == "block" for f in findings), findings


def _build_customer_graph(rt: CustomerRuntime):
    """为单次请求构建绑定运行时依赖的节点集合（纯节点函数，可挂 LangGraph 也可顺序执行）。"""

    def route_intent(state: CustomerAgentState) -> dict[str, Any]:
        kind = state.get("intent") or intent.detect(state.get("question", ""))
        missing_order_no = state.get("missing_order_no", "")
        wants_addr = bool(state.get("wants_addr"))
        wants_cancel = bool(state.get("wants_cancel"))

        if missing_order_no and not wants_addr:
            route = "missing_order"
        elif kind == "social":
            route = "social"
        elif wants_cancel:
            route = "cancel"
        elif wants_addr:
            route = "address"
        elif kind == "price" and rt.product is None:
            route = "price_policy"
        elif intent.needs_product_context(kind) and rt.product is None:
            route = "clarify"
        elif kind in ("stock", "price", "spec"):
            route = "db_fact"
        elif kind in ("logistics", "aftersale"):
            route = "order_policy"
        else:
            route = "knowledge"

        return {
            "intent": kind,
            "route": route,
            "steps_trace": _trace_step(state, f"route_intent:{route}"),
        }

    def handle_direct_rule(state: CustomerAgentState) -> dict[str, Any]:
        route = state.get("route", "")
        question = state.get("question", "")
        missing_order_no = state.get("missing_order_no", "")
        addr_switch_note = state.get("addr_switch_note", "")
        card_kind = state.get("card_kind", order_card.CARD_KIND)

        answer = ""
        source = "fallback"

        if route == "missing_order":
            if rt.my_order_list:
                answer = (
                    f"没查到订单 {missing_order_no}。它可能不属于当前账号，或者单号有几位不对。\n"
                    f"你名下的最近三笔是：{'、'.join(o.id for o in rt.my_order_list[:3])}。"
                    "确认一下是哪一笔，我直接帮你看。"
                )
            else:
                answer = (
                    f"没查到订单 {missing_order_no}，当前账号下也没有订单记录。\n"
                    "常见原因是换过手机、清过小程序缓存，订单落在了旧账号上。"
                    "把**下单时填的手机号**发我，我核验后把这笔订单关联到当前账号，就能往下处理了；"
                    "也可以转人工，让客服按手机号帮你核对。"
                )
            source = "order_not_found"

        elif route == "social":
            answer = rt.social_reply_fn(question)
            source = "social"

        elif route == "cancel":
            if rt.order is None:
                answer = "要取消的话得先确认是哪一笔。回我订单号，或者点「我的订单」选一笔。"
                source = "clarify"
            elif rt.order.status in order_card.CANCELABLE:
                answer = (
                    f"订单 {rt.order.id} 还是「待付款」，没有扣款。"
                    "在「订单与售后」页这一单上点取消就能关掉；需要我帮你转人工取消也可以。"
                )
                source = "order"
            elif rt.order.status in ("已付费", "已付款"):
                answer = (
                    f"订单 {rt.order.id} 已经付过款了，取消要走退款流程，我这边不能直接关单。"
                    "点下面的「转人工」，客服会帮你处理退款。"
                )
                source = "order"
            elif rt.order.status == "已发货":
                answer = (
                    f"订单 {rt.order.id} 已经发货了，取消需要拦截或拒收。"
                    "点下面的「转人工」，客服帮你联系快递看能不能拦截。"
                )
                source = "order"
            else:
                answer = (
                    f"订单 {rt.order.id} 当前是「{rt.order.status}」，这个状态不能直接取消。"
                    "点下面的「转人工」，客服帮你看能怎么处理。"
                )
                source = "order"

        elif route == "address":
            if rt.order is None:
                answer = (
                    "当前账号下还没有可修改的订单。\n"
                    "如果你确实下过单，多半是换设备或清缓存后账号变了——把下单手机号发我，"
                    "核验通过我就把这笔订单关联过来，再给你发地址修改卡。"
                )
                source = "clarify"
            elif rt.order.status in conv_mod.ADDRESS_EDITABLE:
                answer = (
                    f"{addr_switch_note}"
                    f"订单 {rt.order.id} 还在「{rt.order.status}」，可以直接改。"
                    "下面这张卡点「填写新地址」，填完提交就行，订单和物流都会按新地址走。"
                )
                source = "order"
                card_kind = order_card.ADDRESS_CARD_KIND
            else:
                answer = (
                    f"这单已经是「{rt.order.status}」，地址改不了了。"
                    "如果地址填错、货还没到，可以联系客服协调拦截或转寄。"
                )
                source = "order"
                card_kind = order_card.ADDRESS_CARD_KIND

        elif route == "clarify":
            answer = rt.clarify_reply_fn(rt.db, question)
            source = "clarify"

        return {
            "reply": answer,
            "source": source,
            "card_kind": card_kind,
            "generated": False,
            "should_stop": True,
            "steps_trace": _trace_step(state, f"direct_rule:{source}"),
        }

    def rag_retrieve(state: CustomerAgentState) -> dict[str, Any]:
        question = state.get("question", "")
        query = f"{rt.product.title} {question}" if rt.product else question
        scope = rt.product.id if rt.product else "global"

        # 1) 语义缓存快路径（高阈值 0.95）：高频知识问答零延迟直出
        if settings.RAG_SEMANTIC_CACHE_ENABLED:
            try:
                rt.query_vec = embedding.encode_one(query)
                cached = semantic_cache.lookup(rt.query_vec, scope=scope)
                if cached is not None:
                    return {
                        "rag_query": query,
                        "citations": cached["citations"],
                        "reply": cached["answer"],
                        "source": cached["source"],
                        "generated": str(cached["source"]).endswith("+llm"),
                        "cache_hit": True,
                        "cache_similarity": cached["similarity"],
                        "should_stop": True,
                        "steps_trace": _trace_step(
                            state, f"rag_retrieve:semantic_cache_hit({cached['similarity']})"
                        ),
                    }
            except Exception as exc:  # noqa: BLE001  编码失败时跳过缓存，交给常规检索
                logger.debug("semantic cache encode skipped: %s", exc)
                rt.query_vec = None

        # 2) 混合检索（Milvus 向量 + 中文 bigram + 双门槛 + 可选 Cross-Encoder 精排）
        hits = rag.search(rt.db, query, top_k=3)
        citations = [
            {
                "title": h["title"],
                "score": h["score"],
                "vectorScore": h.get("vectorScore", h["score"]),
                "excerpt": h["text"][:80],
            }
            for h in hits
        ]
        top_score = max((h.get("vectorScore", h["score"]) for h in hits), default=None)
        facts = rag.build_context(hits) if hits else ""
        return {
            "rag_query": query,
            "rag_hits": hits,
            "rag_top_score": top_score,
            "citations": citations,
            "facts": facts,
            "cache_hit": False,
            "should_stop": False,
            "steps_trace": _trace_step(state, f"rag_retrieve:hits={len(hits)}"),
        }

    def handle_refusal(state: CustomerAgentState) -> dict[str, Any]:
        if vectorstore.last_error:
            answer = (
                "知识库暂时连不上（向量服务未启动或正在重启），"
                "我不凭记忆编答案。可以先用商品名问库存和价格，或稍后重试。"
            )
            source = "knowledge_unavailable"
        else:
            answer = (
                "这个问题店铺资料里目前没有，我不编造答案。"
                "可以转人工，或换个说法（比如直接问某件商品的库存、价格、售后）。"
            )
            source = "no_knowledge"
        return {
            "reply": answer,
            "source": source,
            "generated": False,
            "should_stop": True,
            "steps_trace": _trace_step(state, f"refusal:{source}"),
        }

    async def generate_reply(state: CustomerAgentState) -> dict[str, Any]:
        route = state.get("route", "")
        kind = state.get("intent", "knowledge")
        question = state.get("question", "")
        order_by = state.get("order_by", "none")
        missing_order_no = state.get("missing_order_no", "")
        raw_history = list(state.get("history") or [])
        trimmed_history = (
            raw_history[:-1]
            if raw_history and raw_history[-1].get("role") == "user"
            else raw_history
        )
        # 分层记忆：超出滑窗时自动生成紧凑摘要 + 保留最近 N 条原话
        summary, recent_history = await memory.build_memory_context(
            state.get("conversation_id", "default"),
            trimmed_history,
        )

        facts = state.get("facts", "")
        source = "fallback"
        fallback_source = "fallback"
        fallback_answer = ""

        if route == "price_policy":
            facts = (
                "价格政策：店铺商品全部明码标价，客服没有单独改价权限；"
                "具体价格需要按商品查询，当前没有指定商品。"
            )
            source = "policy+llm"
            fallback_source = "policy"
            fallback_answer = (
                "价格都是明码标在商品页上的，我这边没有改价权限，给不了额外折扣。"
                "你想看哪一件？说个名字我直接把价格、库存和有没有活动报给你。"
            )
        elif route == "db_fact" and rt.product is not None:
            all_prods = [rt.product, *(rt.extra_products or [])]
            fact_blocks = [rt.product_facts_fn(p) for p in all_prods]
            # 多跳/复合提问：同时问了发货/售后政策时一并附带政策事实，避免漏答子问题
            for extra_intent in (rt.all_intents or []):
                if extra_intent in rt.policy_map:
                    pol = "\n".join(f"{k}：{v}" for k, v in rt.policy_map[extra_intent].items())
                    fact_blocks.append(f"服务政策（{extra_intent}）：\n{pol}")
            facts = "\n\n".join(fact_blocks)
            source = "database+llm"
            fallback_source = "database"
            fallback_answer = "\n".join(rt.answer_from_db_fn(kind, p) for p in all_prods)
        elif route == "order_policy":
            policy = "\n".join(f"{k}：{v}" for k, v in rt.policy_map[kind].items())
            blocks: list[str] = []
            if rt.order is not None:
                blocks.append(order_card.order_facts(rt.order, order_by, len(rt.my_order_list)))
                source = "order+llm"
            else:
                source = "policy+llm"
            blocks.append(f"服务政策：\n{policy}")
            # 如果顾客在问物流/售后时还顺带问了商品库存或价格，把商品事实一并带上
            for p in ([rt.product] if rt.product else []) + list(rt.extra_products or []):
                blocks.append(rt.product_facts_fn(p))
            facts = "\n\n".join(blocks)
            fallback_source = "policy"
            fallback_answer = rt.answer_policy_fn(kind, rt.order)
        elif route == "knowledge":
            hits = state.get("rag_hits") or []
            kb_facts = facts or rag.build_context(hits)
            prod_blocks = [rt.product_facts_fn(p) for p in ([rt.product] if rt.product else []) + list(rt.extra_products or [])]
            facts = "\n\n".join([b for b in (*prod_blocks, kb_facts) if b])
            source = "knowledge+llm"
            fallback_source = "knowledge"
            fallback_answer = rt.fallback_reply_fn(hits) if hits else ""

        answer = ""
        used_llm = False
        is_multi = len(rt.extra_products or []) > 0 or len(rt.all_intents or []) >= 2
        if llm.is_configured():
            try:
                system_tpl = rt.system_prompt
                if is_multi:
                    system_tpl = f"{system_tpl}\n7. 顾客一次问了多个问题或涉及多件商品，请逐条清晰回复，不要遗漏任何子问题。"
                if summary:
                    system_tpl = f"{system_tpl}\n\n【历史对话摘要】\n{summary}"
                msgs = llm.build_prompt_messages(
                    system_template=system_tpl,
                    user_template="【事实】\n{facts}\n\n【顾客问题】\n{question}\n\n【意图】{kind}",
                    variables={
                        "facts": facts or "（本轮没有可用的结构化事实）",
                        "question": question,
                        "kind": kind,
                    },
                    history=recent_history,
                )
                text = await llm.chat(
                    msgs,
                    temperature=0.5,
                    max_tokens=720 if is_multi else 500,
                    scene="customer_agent",
                    route=route,
                )
                answer = (text or "").strip()
                used_llm = bool(answer)
            except Exception as exc:  # noqa: BLE001
                logger.warning("customer_graph llm reply failed: %s", exc)
                answer = ""

        if not answer:
            answer = fallback_answer
            source = fallback_source
            used_llm = False

        # 订单类问答补尾注（告知查的是哪一笔，或提示手机号核验）
        if route == "order_policy":
            tail = rt.orders_note_fn(rt.my_order_list, rt.order, order_by)
            if tail:
                answer = f"{answer.rstrip()}\n{tail}"
                if source == "policy":
                    source = "order"
            elif rt.order is None and not missing_order_no:
                answer = (
                    f"{answer.rstrip()}\n"
                    "另外，当前账号下没查到订单。如果你下过单，把下单手机号发我，"
                    "我核验后会把订单关联到当前账号。"
                )

        return {
            "session_summary": summary,
            "facts": facts,
            "reply": answer,
            "source": source,
            "generated": used_llm,
            "steps_trace": _trace_step(state, f"generate_reply:{'llm' if used_llm else 'fallback'}"),
        }

    def compliance_post_check(state: CustomerAgentState) -> dict[str, Any]:
        reply = state.get("reply", "")
        facts = state.get("facts", "")
        route = state.get("route", "")
        kind = state.get("intent", "knowledge")
        used_llm = bool(state.get("generated"))

        blocked = False
        findings: list[dict[str, Any]] = []
        if used_llm and reply:
            blocked, findings = _check_reply_compliance(reply, facts)
            if blocked:
                logger.warning("客服回复触发合规后检拦截（route=%s）：%s", route, findings)
                # 触发极限词或错价时，立即切回事实兜底模板，绝不向顾客输出违规/错价回复
                if route == "db_fact" and rt.product is not None:
                    reply = rt.answer_from_db_fn(kind, rt.product)
                    source = "database"
                elif route == "order_policy":
                    reply = rt.answer_policy_fn(kind, rt.order)
                    source = "policy"
                elif route == "knowledge" and state.get("rag_hits"):
                    reply = rt.fallback_reply_fn(state["rag_hits"])
                    source = "knowledge"
                else:
                    reply = validator.LIMIT_RE.sub("", reply).strip() or reply
                    source = state.get("source", "fallback")
                return {
                    "reply": reply,
                    "source": source,
                    "generated": False,
                    "compliance_findings": findings,
                    "compliance_blocked": True,
                    "steps_trace": _trace_step(state, "compliance_post_check:blocked_fallback"),
                }

        # 合规通过且为知识问答 LLM 回复时，写入语义缓存供后续高频相似问题复用
        if (
            route == "knowledge"
            and used_llm
            and not blocked
            and rt.query_vec is not None
            and state.get("citations")
        ):
            scope = rt.product.id if rt.product else "global"
            semantic_cache.store(
                rt.query_vec,
                answer=reply,
                citations=state.get("citations") or [],
                source=state.get("source", "knowledge+llm"),
                scope=scope,
                query_text=state.get("question", ""),
            )

        return {
            "compliance_findings": findings,
            "compliance_blocked": False,
            "steps_trace": _trace_step(state, "compliance_post_check:pass"),
        }

    def _edge_after_route(state: CustomerAgentState) -> str:
        route = state.get("route", "")
        if route in ("missing_order", "social", "cancel", "address", "clarify"):
            return "handle_direct_rule"
        if route == "knowledge":
            return "rag_retrieve"
        return "generate_reply"

    def _edge_after_rag(state: CustomerAgentState) -> str:
        if state.get("cache_hit") or state.get("should_stop"):
            return "end"
        if not state.get("rag_hits"):
            return "handle_refusal"
        return "generate_reply"

    nodes = {
        "route_intent": route_intent,
        "handle_direct_rule": handle_direct_rule,
        "rag_retrieve": rag_retrieve,
        "handle_refusal": handle_refusal,
        "generate_reply": generate_reply,
        "compliance_post_check": compliance_post_check,
        "edge_after_route": _edge_after_route,
        "edge_after_rag": _edge_after_rag,
    }
    return nodes


async def _run_sequential_fallback(
    init_state: CustomerAgentState,
    nodes: dict[str, Any],
) -> CustomerAgentState:
    """无 LangGraph 依赖或关闭开关时的等价顺序执行器（复用同一批纯节点函数）。"""
    state: CustomerAgentState = dict(init_state)
    state.update(nodes["route_intent"](state))
    nxt = nodes["edge_after_route"](state)
    if nxt == "handle_direct_rule":
        state.update(nodes["handle_direct_rule"](state))
        return state
    if nxt == "rag_retrieve":
        state.update(nodes["rag_retrieve"](state))
        nxt2 = nodes["edge_after_rag"](state)
        if nxt2 == "end":
            return state
        if nxt2 == "handle_refusal":
            state.update(nodes["handle_refusal"](state))
            return state
    state.update(await nodes["generate_reply"](state))
    state.update(nodes["compliance_post_check"](state))
    return state


async def run_customer_graph(
    *,
    init_state: CustomerAgentState,
    runtime: CustomerRuntime,
) -> CustomerAgentState:
    """执行客服 LangGraph 状态机（失败自动降级等价顺序执行，永不因编排层报 500）。"""
    t0 = time.perf_counter()
    nodes = _build_customer_graph(runtime)
    use_lg = LANGGRAPH_AVAILABLE and settings.AGENT_USE_LANGGRAPH
    engine = "langgraph" if use_lg else "sequential_fallback"

    # 每轮必须显式重置上一轮留在 MemorySaver checkpoint 里的临时输出字段，
    # 否则 Turn 1 的 should_stop=True / reply / source 会串到 Turn 2（导致新问题复读上一轮回复）。
    turn_state: CustomerAgentState = {
        "route": "",
        "rag_query": "",
        "rag_hits": [],
        "rag_top_score": None,
        "citations": [],
        "facts": "",
        "cache_hit": False,
        "cache_similarity": 0.0,
        "reply": "",
        "source": "",
        "generated": False,
        "compliance_blocked": False,
        "compliance_findings": [],
        "should_stop": False,
        "steps_trace": [],
        **init_state,
    }
    if use_lg:
        try:
            builder = StateGraph(CustomerAgentState)
            builder.add_node("route_intent", nodes["route_intent"])
            builder.add_node("handle_direct_rule", nodes["handle_direct_rule"])
            builder.add_node("rag_retrieve", nodes["rag_retrieve"])
            builder.add_node("handle_refusal", nodes["handle_refusal"])
            builder.add_node("generate_reply", nodes["generate_reply"])
            builder.add_node("compliance_post_check", nodes["compliance_post_check"])
            builder.set_entry_point("route_intent")
            builder.add_conditional_edges(
                "route_intent",
                nodes["edge_after_route"],
                {
                    "handle_direct_rule": "handle_direct_rule",
                    "rag_retrieve": "rag_retrieve",
                    "generate_reply": "generate_reply",
                },
            )
            builder.add_edge("handle_direct_rule", END)
            builder.add_conditional_edges(
                "rag_retrieve",
                nodes["edge_after_rag"],
                {
                    "end": END,
                    "handle_refusal": "handle_refusal",
                    "generate_reply": "generate_reply",
                },
            )
            builder.add_edge("handle_refusal", END)
            builder.add_edge("generate_reply", "compliance_post_check")
            builder.add_edge("compliance_post_check", END)

            compiled = builder.compile(checkpointer=_CUSTOMER_CHECKPOINTER)
            tid = turn_state.get("conversation_id") or "default"
            result: CustomerAgentState = await compiled.ainvoke(
                turn_state,
                config={"configurable": {"thread_id": tid}, "recursion_limit": 12},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("customer LangGraph failed, fallback to sequential: %s", exc)
            engine = "sequential_fallback"
            result = await _run_sequential_fallback(turn_state, nodes)
    else:
        result = await _run_sequential_fallback(turn_state, nodes)

    llm_trace.record_trace(
        scene="customer_graph",
        route=str(result.get("route") or result.get("intent") or ""),
        model=settings.LLM_MODEL if result.get("generated") else "",
        rag_top_score=result.get("rag_top_score"),
        cache_hit=bool(result.get("cache_hit")),
        blocked=bool(result.get("compliance_blocked")),
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        status="ok",
        meta={
            "engine": engine,
            "source": result.get("source", ""),
            "steps": result.get("steps_trace", []),
        },
    )
    return result


def customer_topology() -> dict[str, Any]:
    return {
        "name": "CustomerServiceGraph",
        "engine": "langgraph" if (LANGGRAPH_AVAILABLE and settings.AGENT_USE_LANGGRAPH) else "sequential_fallback",
        "checkpointer": "MemorySaver" if _CUSTOMER_CHECKPOINTER is not None else "none",
        "recursionLimit": 12,
        "nodes": [
            "route_intent",
            "handle_direct_rule",
            "rag_retrieve",
            "handle_refusal",
            "generate_reply",
            "compliance_post_check",
        ],
        "routes": [
            "missing_order",
            "social",
            "cancel",
            "address",
            "price_policy",
            "clarify",
            "db_fact",
            "order_policy",
            "knowledge",
        ],
    }
