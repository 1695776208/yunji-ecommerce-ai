"""智能客服与舆情：评论情感巡检 + 基于知识库 RAG 的可溯源问答。

回答链路（顺序固定，便于排障）：
    意图判定 → 事实装配（商品库 / 服务政策 / 订单 / 知识库）→ 大模型组织语言 → 兜底模板

两条纪律：
1. 事实优先落库。库存、价格、天数这类数字只能来自 products 表，大模型只负责把它们说人话。
2. 大模型不可用或返回异常时，退回模板并如实标注来源，不假装是模型生成的。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.config import settings
from app.db import get_db
from app.models import ChatMessage, Order, Product
from app.schemas import (
    AgentAddressCardIn,
    AgentCustomerAddressIn,
    AgentCustomerNoteIn,
    AgentPhoneIn,
    AgentAddressIn,
    AgentAttachOrderIn,
    AgentLoginIn,
    AgentNoteIn,
    AgentQuickLoginIn,
    AgentRefundIn,
    AgentRemarkIn,
    AgentReplyIn,
    AgentShipIn,
    ChatMessageOut,
    ChatSendIn,
)
from app.agent import CustomerRuntime, customer_topology, run_customer_graph
from app.services import agent_auth, agent_ops, conversation as conv, identity, intent, llm, memory, order_card, rag, reranker, semantic_cache, vectorstore
from app.services import conversation as conv_mod
from app.services import sentiment as sentiment_svc

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/chat", tags=["客服"])

# 店铺服务政策：只写「已经在页面上对客户承诺过」的条目。
# 没有依据的条目（例如发票、赠品）故意留空，让模型如实说「不确定」并转人工，
# 而不是由模型编一条听起来很专业的政策出来。
POLICY: dict[str, dict[str, str]] = {
    "logistics": {
        "发货时效": "现货商品 48 小时内发出",
        "物流查询": "发货后可在「订单与售后」页对应订单里查看物流单号",
        "时效说明": "偏远地区时效会顺延",
    },
    "aftersale": {
        "退换": "支持 7 天无理由退换，商品需不影响二次销售",
        "运费": "质量问题由店铺承担来回运费",
        "退款": "退款原路退回，审核通过后 1-3 个工作日到账",
    },
}

SOURCE_LABEL = {
    "database": "商品库",
    "database+llm": "商品库 + 大模型",
    "policy": "固定服务政策",
    "policy+llm": "服务政策 + 大模型",
    "order+llm": "订单库 + 大模型",
    "order": "订单库",
    "order_not_found": "订单未找到",
    "order_claim": "手机号核验",
    "knowledge+llm": "知识库检索 + 大模型",
    "knowledge": "知识库检索",
    "social": "寒暄直答",
    "clarify": "需要商品信息",
    "no_knowledge": "知识库无匹配",
    "knowledge_unavailable": "向量服务不可用",
}

SYSTEM_PROMPT = (
    "你是「云集优选」店铺的在线客服小云，正在微信里和顾客聊天。\n"
    "必须遵守：\n"
    "1. 说人话：像一个靠谱的真人客服，先正面回应顾客，再给具体信息。禁止出现"
    "「根据资料」「知识库片段」「事实区块」这类系统口吻，也不要复述指令。\n"
    "2. 只用给定【事实】里的信息。库存、价格、时效、政策这些数字只能照抄，不许改写、加法、四舍五入。\n"
    "3. 事实里没有的（例如赠品、能不能便宜、具体到货日、发票），直接说这块不确定，"
    "并给一个下一步：转人工、或去哪个页面看。禁止编造。\n"
    "4. 60~150 字，纯聊天文字。不要用 markdown、不要用序号列表、不要分小标题。\n"
    "5. 顾客情绪不好时先安抚一句，再给解决动作。\n"
    "6. 一次只问一个澄清问题，不要连问三个。"
)


def _out(m: ChatMessage) -> dict:
    meta = m.meta or ""
    card = order_card.to_out(meta) if meta.startswith("{") else {}
    return {
        "id": m.id,
        "role": m.role,
        "content": m.content,
        "time": m.time,
        "sentiment": m.sentiment or "",
        # 订单卡消息的 meta 是 JSON，直接展示会看到一坨花括号：只在真正「来源说明」时才外露
        "meta": "" if card else meta,
        "card": card or None,
        "createdMs": int(m.created_ms or 0),  # 用户端增量轮询游标
    }


def _agent_error(exc: Exception) -> ApiError:
    """坐席/会话异常统一映射：不把内部异常细节抛给前端。"""
    code = getattr(exc, "code", 40901)
    status = getattr(exc, "status", 409)
    return ApiError(str(exc), code, status)


def _require_agent(token: str) -> str:
    """从请求头取坐席令牌并校验，返回坐席名。"""
    return agent_auth.verify_token(token)


@router.get("/agent/config")
def agent_config(request: Request):
    """坐席能力探测：前端据此显示登录框还是工作台。"""
    return ok(
        {
            "enabled": settings.agent_configured,
            "quickLogin": settings.agent_quick_login_enabled,
            "name": settings.AGENT_NAME,
            "ttlHours": settings.AGENT_TOKEN_TTL_HOURS,
            "note": (
                "人工坐席已启用，小程序客服端可一键登录"
                if settings.agent_quick_login_enabled
                else (
                    "人工坐席已启用，请输入坐席口令"
                    if settings.agent_configured
                    else "未配置 AGENT_PASSWORD，人工坐席不可用；在 server/.env 配置后重启"
                )
            ),
        },
        request,
    )


@router.post("/agent/login")
def agent_login(payload: AgentLoginIn, request: Request):
    """坐席口令登录，返回签名令牌；后续坐席接口在 X-Agent-Token 头带令牌。"""
    try:
        return ok(agent_auth.issue_token(payload.password, payload.name), request)
    except agent_auth.AgentAuthError as exc:
        raise _agent_error(exc) from exc


@router.post("/agent/quick-login")
def agent_quick_login(payload: AgentQuickLoginIn, request: Request):
    """演示用一键坐席登录：服务端用已配置口令签发同类令牌，客户端不接触口令。"""
    try:
        return ok(agent_auth.issue_demo_token(payload.name), request)
    except agent_auth.AgentAuthError as exc:
        raise _agent_error(exc) from exc


@router.get("/agent/conversations")
def agent_conversations(
    request: Request,
    status: str = Query(""),
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席会话列表。令牌通过 Header 传；FastAPI 用 alias 从 Header 取需要 Header 参数，
    这里同时支持 query 便于排障，真正校验在 _require_agent。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        _require_agent(token)
        return ok(
            {
                "items": conv.list_conversations(db, status=status),
                "summary": conv.summary(db),
            },
            request,
        )
    except (agent_auth.AgentAuthError, conv.ConversationError) as exc:
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/claim")
def agent_claim(
    conversation_id: str,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = conv.claim(db, conversation_id, agent)
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/reply")
def agent_reply(
    conversation_id: str,
    payload: AgentReplyIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        if not payload.content.strip():
            raise ApiError("回复内容不能为空", 40046, 400)
        msg = conv.agent_reply(db, conversation_id, agent, payload.content.strip())
        db.commit()
        return ok(_out(msg), request)
    except (agent_auth.AgentAuthError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/release")
def agent_release(
    conversation_id: str,
    payload: AgentNoteIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = conv.release_to_ai(db, conversation_id, agent, payload.note)
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/close")
def agent_close(
    conversation_id: str,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = conv.close(db, conversation_id, agent)
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.get("/agent/conversations/{conversation_id}/messages")
def agent_messages(
    conversation_id: str,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        _require_agent(token)
        return ok(list_messages(request, conversation_id, db).get("data", []), request)
    except agent_auth.AgentAuthError as exc:
        raise _agent_error(exc) from exc


@router.get("/agent/conversations/{conversation_id}/customer")
def agent_customer(
    conversation_id: str,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席查看这位顾客的档案：订单列表、地址簿、消费统计。

    权限：只有该会话的接管坐席能看；waiting 状态下查看即登记接管；
    已被其他坐席接管、或会话不在进行中，一律 403。顾客资料不对外开放。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.customer_profile(db, conversation_id, agent)
        if result.get("isOwner") and result.get("status") == conv.STATUS_HUMAN:
            # 登记式接管会改状态与 assignee，必须提交，否则前端看到的状态还是 waiting
            db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/attach-order")
def agent_attach_order(
    conversation_id: str,
    payload: AgentAttachOrderIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席按订单号把某一单挂进当前会话，并在会话里发一张订单卡给顾客确认。

    等价于抖音/淘宝客服台里「输入订单号 → 调出这一单 → 发送订单信息」那一步。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.add_order_to_conversation(
            db, conversation_id, agent, payload.orderNo
        )
        card = order_card.order_card(db.get(Order, result["order"]["id"]))
        content = (
            f"为您核对的是订单 {card['id']}：{card['product']} × {card['qty']}，"
            f"金额 ¥{card['amount']:g}，当前状态「{card['status']}」。"
        )
        msg = conv.agent_reply(db, conversation_id, agent, content)
        order_card.with_card(msg, card)
        db.commit()
        return ok({**result, "message": _out(msg), "card": card}, request)
    except (
        agent_auth.AgentAuthError,
        agent_ops.AgentOrderError,
        conv.ConversationError,
    ) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.patch("/agent/orders/{order_id}/address")
def agent_update_address(
    order_id: str,
    payload: AgentAddressIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服代改订单收货地址：必须是该会话接管坐席，且订单属于这位顾客、未发货。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.update_order_address(
            db,
            payload.conversationId,
            agent,
            order_id,
            payload.name,
            payload.phone,
            payload.region,
            payload.detail,
            payload.syncToBook,
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.get("/agent/conversations/{conversation_id}/lookup-order")
def agent_lookup_order(
    conversation_id: str,
    request: Request,
    orderNo: str = Query(""),
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席按订单号反查归属：解释「顾客说的这单为什么不在他的列表里」。

    只读，不动订单、不发消息；要求是该会话的接管坐席。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        return ok(agent_ops.lookup_order_for_agent(db, conversation_id, agent, orderNo), request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError, conv.ConversationError) as exc:
        raise _agent_error(exc) from exc


@router.get("/agent/conversations/{conversation_id}/orders-by-phone")
def agent_orders_by_phone(
    conversation_id: str,
    request: Request,
    phone: str = Query(""),
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席按顾客报的手机号查订单，并标出哪些还没关联到这位顾客。

    典型场景：顾客换过设备/清过缓存，客服端订单列表是空的，
    让顾客报下单手机号，坐席一查就能把订单找回来。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        return ok(
            agent_ops.orders_by_phone_for_agent(db, conversation_id, agent, phone), request
        )
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError, conv.ConversationError) as exc:
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/claim-orders")
def agent_claim_orders(
    conversation_id: str,
    payload: AgentPhoneIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """核身后把该手机号名下的订单关联到当前会话顾客（会改订单归属）。

    权限比只读更严：必须是该会话的接管坐席；关联结果写系统消息，顾客端可见。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.claim_orders_for_customer(
            db, conversation_id, agent, payload.phone
        )
        profile = agent_ops.customer_profile(db, conversation_id, agent)
        db.commit()
        return ok({**result, "profile": profile}, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError, conv.ConversationError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/orders/{order_id}/address-card")
def agent_send_address_card(
    order_id: str,
    payload: AgentAddressCardIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """坐席把「地址修改卡」推给顾客，由顾客自己在会话里提交。

    已发货/售后中也能推，卡上会显示锁定原因并置灰，避免客服口头解释半天。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        cid = payload.conversationId or ""
        result = agent_ops.push_address_card(db, cid, agent, order_id)
        card = order_card.address_card(db.get(Order, order_id))
        content = (
            "收货信息我帮你放在下面这张卡里了，直接改成正确的地址提交就行。"
            if card["canEdit"]
            else f"{card['lockReason']}。需要的话我帮你联系快递处理。"
        )
        msg = conv.agent_reply(db, cid, agent, content)
        order_card.with_card(msg, card, order_card.ADDRESS_CARD_KIND)
        db.commit()
        # 注意不要写成 {**result, "card": card}：result 里已有 order 键，
        # 展开后再放 card 虽然不冲突，但调用方容易误读成「card 是订单」。
        return ok(
            {
                "order": result["order"],
                "canEdit": result["canEdit"],
                "addressCard": card,
                "message": _out(msg),
            },
            request,
        )
    except (
        agent_auth.AgentAuthError,
        agent_ops.AgentOrderError,
        conv.ConversationError,
    ) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/orders/{order_id}/ship")
def agent_ship_order(
    order_id: str,
    payload: AgentShipIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服代发货：仅「已付款」订单可推「已发货」，并写物流单号。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.ship_order(
            db, payload.conversationId, agent, order_id, payload.logistics
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/orders/{order_id}/remark")
def agent_order_remark(
    order_id: str,
    payload: AgentRemarkIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服给订单写内部备注，不发消息打扰顾客。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.set_order_remark(
            db, payload.conversationId, agent, order_id, payload.remark
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/orders/{order_id}/refund")
def agent_refund_order(
    order_id: str,
    payload: AgentRefundIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服代提退款 / 确认退款到账。

    已付款 · 已发货 → 退款中（受理，钱未到）；退款中 → 已退款（确认原路退回）。
    每一步都往会话写系统消息，顾客端轮询看得到进度。
    """
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.refund_order(
            db, payload.conversationId, agent, order_id, payload.reason
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/addresses")
def agent_save_customer_address(
    conversation_id: str,
    payload: AgentCustomerAddressIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服代顾客新增 / 修改地址簿条目（不动订单地址快照）。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.save_customer_address(
            db, payload.conversationId or conversation_id, agent, payload.model_dump()
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.post("/agent/conversations/{conversation_id}/customer-note")
def agent_customer_note(
    conversation_id: str,
    payload: AgentCustomerNoteIn,
    request: Request,
    x_agent_token: str = Query("", alias="X-Agent-Token"),
    db: Session = Depends(get_db),
):
    """客服给顾客写服务备注（换班交接用，不发给顾客）。"""
    token = request.headers.get("X-Agent-Token") or x_agent_token
    try:
        agent = _require_agent(token)
        result = agent_ops.set_customer_note(
            db, payload.conversationId or conversation_id, agent, payload.note
        )
        db.commit()
        return ok(result, request)
    except (agent_auth.AgentAuthError, agent_ops.AgentOrderError) as exc:
        db.rollback()
        raise _agent_error(exc) from exc


@router.get("/session")
def session_state(
    request: Request,
    conversationId: str = Query("default"),
    db: Session = Depends(get_db),
):
    """用户侧轮询：拿会话状态 + 游标之后的新消息。人工回复靠这里送达。"""
    since = int(request.query_params.get("since", "0") or 0)
    rows = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.conversation_id == conversationId,
            ChatMessage.created_ms > since,
        )
        .order_by(ChatMessage.created_ms.asc(), ChatMessage.id.asc())
        .all()
    )
    conv_row = db.get(conv.ChatConversation, conversationId)
    return ok(
        {
            "status": conv_row.status if conv_row else conv.STATUS_AI,
            "assignee": (conv_row.assignee if conv_row else "") or "",
            "messages": [_out(m) for m in rows],
            "cursor": max([m.created_ms for m in rows], default=since),
        },
        request,
    )


@router.get("/messages")
def list_messages(
    request: Request,
    conversationId: str = Query("default"),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.conversation_id == conversationId)
        .order_by(ChatMessage.created_at.asc(), ChatMessage.created_ms.asc(), ChatMessage.id.asc())
        .all()
    )
    return ok([_out(m) for m in rows], request)


def _history(db: Session, conversation_id: str, limit: int = 6) -> list[dict]:
    rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.created_ms.desc())
        .limit(limit)
        .all()
    )
    rows.reverse()
    # 不要把「客服：」「顾客：」写进 content：模型会照着模仿，回复里就会出现
    # 「客服：客服：…」这种双重前缀。角色交给 role 字段表达就够了。
    return [
        {"role": "user" if m.role == "user" else "assistant", "content": m.content}
        for m in rows
    ]


def _pick_products(db: Session, payload: ChatSendIn, question: str) -> list[Product]:
    """定位商品（支持多商品问句）：问句显式提到的商品优先于页面带入的 productId，避免问椅子却回保温杯。"""
    rows = (
        db.query(Product.id, Product.title)
        .filter(Product.status == "在售")
        .order_by((Product.stock > 0).desc(), Product.sales.desc())
        .all()
    )
    pairs = [(r[0], r[1]) for r in rows]
    matched = intent.match_products_multi(question, pairs, limit=3)
    if matched:
        found: list[Product] = []
        for pid, _ in matched:
            p = db.get(Product, pid)
            if p is not None:
                found.append(p)
        if found:
            return found

    # 问句里没出现其他商品名，才沿用入口页绑定的 productId（如「这款有现货吗」「能装咖啡吗」）
    if payload.productId:
        p = db.get(Product, payload.productId)
        if p is not None:
            return [p]
    return []


def _pick_product(db: Session, payload: ChatSendIn, question: str) -> Product | None:
    items = _pick_products(db, payload, question)
    return items[0] if items else None


def _find_order(db: Session, payload: ChatSendIn, question: str) -> Order | None:
    """旧入口：保留给「订单号直查」，新逻辑统一走 order_card.resolve。

    注意：这里不再按 clientId 兜底最近一单——带归属校验的定位在 resolve 里做，
    避免两套口径（一个校验归属、一个不校验）同时存在。
    """
    m = re.search(r"\b([oO]-[0-9a-zA-Z]{6,20})\b", question or "")
    if m:
        return db.get(Order, m.group(1))
    if payload.orderId:
        return db.get(Order, payload.orderId)
    return None


def _product_facts(p: Product) -> str:
    lines = [
        f"商品：{p.title}",
        f"售价：{p.price:g} 元",
        f"库存：{p.stock} 件",
        f"渠道：{p.platform}",
    ]
    if p.description:
        lines.append(f"商品描述：{p.description[:300]}")
    if p.stock <= 0:
        lines.append("当前状态：已缺货")
    elif p.stock < 20:
        lines.append("当前状态：库存偏紧")
    return "\n".join(lines)


def _order_facts(o: Order) -> str:
    return order_card.order_facts(o, "explicit", 1)


def _orders_note(orders: list["Order"], matched: "Order | None", matched_by: str) -> str:
    """在回答末尾补一句「这是哪一单」，顾客不用再问「你查到的是哪个」。

    只在确实是最近一单、或有多笔订单可换指时才加，避免每句话都拖一条尾巴。
    """
    if matched is None or not orders:
        return ""
    if matched_by == "latest":
        tail = f"（我按你最近一笔订单查的：{matched.id}）"
        others = [o for o in orders if o.id != matched.id][:2]
        if others:
            tail += "要换成 " + "、".join(o.id for o in others) + " 的话，回我单号就行。"
        return tail
    return ""


async def _llm_reply(question: str, facts: str, history: list[dict], kind: str) -> str:
    msgs: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    msgs.extend(history[:-1] if history and history[-1]["role"] == "user" else history)
    msgs.append(
        {
            "role": "user",
            "content": f"【事实】\n{facts or '（本轮没有可用的结构化事实）'}\n\n【顾客问题】\n{question}\n\n【意图】{kind}",
        }
    )
    text = await llm.chat(msgs, temperature=0.5, max_tokens=500)
    return (text or "").strip()


def _social_reply(question: str) -> str:
    q = question or ""
    if any(w in q for w in ("谢谢", "多谢", "感谢", "辛苦")):
        return "不客气～有任何商品、库存或售后的问题随时喊我，我都在。"
    if any(w in q for w in ("转人工", "人工")):
        return "可以，我这边帮你转人工客服。人工上线前你也可以先说要咨询的商品或订单号，我先帮你把信息查出来。"
    if any(w in q for w in ("你是谁", "你能做", "你能干", "怎么用")):
        return "我是店铺的在线客服小云。能帮你查商品库存和价格、看订单物流、讲售后政策，也能根据店铺资料讲清楚商品的卖点差别。"
    if any(w in q for w in ("拜拜", "再见")):
        return "好的，祝你购物愉快～有需要随时来找我。"
    return "你好呀～我是店铺客服小云。想了解哪件商品的库存、价格，或者要查订单物流，直接跟我说就行。"


def _clarify_reply(db: Session, question: str) -> str:
    rows = db.query(Product.id, Product.title).filter(Product.status == "在售").all()
    candidates = intent.rank_products(question, [(r[0], r[1]) for r in rows], limit=3)
    if not candidates:
        top = (
            db.query(Product)
            .filter(Product.status == "在售")
            .order_by(Product.sales.desc())
            .limit(3)
            .all()
        )
        candidates = [(p.id, p.title, 0.0) for p in top]
    names = "、".join(t for _, t, _ in candidates[:3])
    return f"你想问的是哪一件？我这边在售的有：{names}。说一下名字我马上给你查库存和价格。"


@router.post("/messages")
async def send_message(payload: ChatSendIn, request: Request, db: Session = Depends(get_db)):
    if not payload.content.strip():
        raise ApiError("消息不能为空")

    now_ms = int(time.time() * 1000)
    now = datetime.now().strftime("%H:%M")
    question = payload.content.strip()
    history = _history(db, payload.conversationId, limit=24)

    # 会话首现时落库并回写 clientId：小程序靠它让坐席认出是哪个客户
    conversation = conv.ensure(db, payload.conversationId, payload.clientId)

    # 会话已结束（closed）后顾客又发消息：先重开会话，再按「要不要人工」分流。
    # 不重开的话，消息只是落库、状态仍是 closed，顾客端一直显示「人工服务中」却永远没人回。
    reopened = False
    if conversation.status == conv.STATUS_CLOSED:
        conversation.status = conv.STATUS_AI
        conversation.assignee = ""
        conversation.unread = 0
        conversation.released_at = ""
        db.flush()
        reopened = True

    ai_mode = conversation.status == conv.STATUS_AI

    user_msg = ChatMessage(
        id=f"m-{uuid.uuid4().hex[:10]}",
        conversation_id=payload.conversationId,
        role="user",
        content=question,
        time=now,
        sentiment=sentiment_svc.classify(question),
        created_ms=now_ms,
        is_read=0 if not ai_mode else 1,  # 人工模式下等坐席读
    )
    db.add(user_msg)
    conv.touch(db, payload.conversationId, question, "user", unread_delta=0 if ai_mode else 1)

    # 人工接管中：只落用户消息，不调大模型、不生成 AI 回复。
    # 坐席回复由 /agent/.../reply 写入，用户端靠 /session 轮询看到。
    if not ai_mode:
        db.commit()
        return ok(
            {
                "user": _out(user_msg),
                "ai": None,
                "citations": [],
                "intent": "",
                "source": "human",
                "sourceLabel": "人工客服处理中",
                "generated": False,
                "mode": conversation.status,
                "productId": "",
                "orderId": "",
            },
            request,
        )

    # 从历史记录抽取极简上轮用户主题，供本地 INT8 ONNX 路由器解析多轮省略指代
    prev_user_ctx = ""
    for hm in reversed(history):
        if hm.get("role") == "user" and (hm.get("content") or "").strip():
            cand = str(hm.get("content") or "").strip()
            if cand != question:
                prev_user_ctx = cand[:48]
                break
    route_info = intent.detect_hybrid(question, prev_context=prev_user_ctx)
    kind = str(route_info["intent"])

    # 用户直接说「转人工」：先切状态机，再落这条消息；本条不再让 AI 抢答。
    # 之后同一会话的消息都走人工模式，直到坐席移交回 AI。
    wants_human = any(w in question for w in ("转人工", "人工客服", "真人客服", "找人工"))
    if wants_human and ai_mode:
        conv.handoff(db, payload.conversationId, "用户消息触发")
        conversation = db.get(conv.ChatConversation, payload.conversationId)
        db.flush()
        user_msg.is_read = 0
        conv.touch(db, payload.conversationId, question, "user", unread_delta=1)
        db.commit()
        notice = ChatMessage(
            id=f"m-{uuid.uuid4().hex[:10]}",
            conversation_id=payload.conversationId,
            role="system",
            content="已为你转接人工客服，客服接入后会在本会话直接回复你。",
            time=now,
            created_ms=now_ms + 1,
            is_read=1,
            meta="系统提示",
        )
        db.add(notice)
        db.commit()
        return ok(
            {
                "user": _out(user_msg),
                "ai": _out(notice),
                "citations": [],
                "intent": kind,
                "source": "handoff",
                "sourceLabel": "已转人工",
                "generated": False,
                "mode": conv.STATUS_WAITING,
                "productId": "",
                "orderId": "",
            },
            request,
        )

    # ---- 手机号核身：把落在旧账号 / 空归属下的订单关联回当前顾客 ----
    # 触发条件刻意收窄：消息里带完整 11 位手机号，且这个号码名下确实有订单才处理；
    # 号码查不到时不打断正常问答（顾客可能只是在报联系人电话）。
    phone = identity.extract_mobile(question)
    if phone:
        cid_now = payload.clientId or conversation.client_id or ""
        try:
            claim = identity.claim_orders(db, cid_now, phone) if cid_now else None
        except ValueError:
            claim = None
        if claim and claim["matched"]:
            hits = claim["claimed"] or claim["alreadyMine"]
            latest = sorted(hits, key=lambda o: o.created_at or datetime.min, reverse=True)[0]
            if claim["claimed"]:
                answer = (
                    f"核验通过：手机号 {claim['phone']} 名下查到 {claim['matched']} 笔订单，"
                    f"已关联到当前账号（{len(claim['claimed'])} 笔）。\n"
                    f"最近一笔是 {latest.id}，当前「{latest.status}」，下面这张卡就是它。"
                    "要改地址、查物流直接跟我说。"
                )
            else:
                answer = (
                    f"手机号 {claim['phone']} 名下的 {claim['matched']} 笔订单本来就在当前账号下，"
                    f"最近一笔是 {latest.id}，当前「{latest.status}」。"
                )
            claimed_ids = "、".join(o.id for o in claim["claimed"][:5])
            ai_msg = ChatMessage(
                id=f"m-{uuid.uuid4().hex[:10]}",
                conversation_id=payload.conversationId,
                role="ai",
                content=answer,
                time=now,
                sentiment="",
                created_ms=now_ms + 1,
                meta=_meta_text(kind, "order_claim", []),
            )
            order_card.with_card(ai_msg, order_card.order_card(latest))
            db.add(ai_msg)
            if claimed_ids:
                conv.add_system_message(
                    db,
                    payload.conversationId,
                    f"已按手机号 {claim['phone']} 核验，{len(claim['claimed'])} 笔订单关联到当前账号：{claimed_ids}",
                )
            db.commit()
            return ok(
                {
                    "user": _out(user_msg),
                    "ai": _out(ai_msg),
                    "citations": [],
                    "intent": kind,
                    "source": "order_claim",
                    "sourceLabel": SOURCE_LABEL["order_claim"],
                    "generated": False,
                    "productId": "",
                    "orderId": latest.id,
                    "orderMatchedBy": "phone",
                },
                request,
            )

    picked_products = _pick_products(db, payload, question)
    product = picked_products[0] if picked_products else None
    extra_products = picked_products[1:] if len(picked_products) > 1 else []
    all_intents = intent.detect_all(question)
    # 订单定位只按本人归属查：顾客给了单号就认单号，没给就取最近一单，并把这单渲染成卡片
    order: Order | None = None
    order_by = "none"
    my_order_list: list[Order] = []
    # 顾客说「改地址」/「取消订单」时，合并确定性关键词与本地 INT8 ONNX `order_action` 识别信号
    wants_addr = order_card.wants_address_change(question) or bool(route_info.get("wantsAddrHint"))
    wants_cancel = order_card.wants_cancel(question) or bool(route_info.get("wantsCancelHint"))
    if kind in ("logistics", "aftersale") or any(i in ("logistics", "aftersale") for i in all_intents) or wants_addr or wants_cancel:
        order, order_by, my_order_list = order_card.resolve(
            db, payload.clientId or conversation.client_id or "", question, payload.orderId or ""
        )
    # 顾客说「改地址」但没点名单号、而最近一单已发货：
    # 直接推一张锁定卡等于把问题丢回去。order_card.pick_address_target 会先看
    # 他名下还有没有可改的单，有就自动调出最近一笔可改的，并说明换了哪一单。
    addr_switch_note = ""
    if wants_addr:
        given_no = order_card.extract_order_no(question) or (payload.orderId or "").strip()
        order, addr_switch_note = order_card.pick_address_target(
            my_order_list, order, given_no
        )
        if addr_switch_note:
            order_by = "latest_editable"

    # 顾客贴了单号却没定位到：要么这单不属于当前账号，要么单号打错。
    # 这种情况必须点明，不能拿「去订单页看」的模板答复敷衍过去——顾客会以为系统坏了。
    missing_order_no = ""
    if order is None:
        given = order_card.extract_order_no(question) or (payload.orderId or "").strip()
        if given:
            missing_order_no = given

    # 编排层接管：意图路由 → 语义缓存/RAG → 分层记忆 + LangChain 网关 → 合规后检（含顺序降级兜底）
    graph_result = await run_customer_graph(
        init_state={
            "conversation_id": payload.conversationId,
            "client_id": payload.clientId or conversation.client_id or "",
            "question": question,
            "history": history,
            "intent": kind,
            "wants_addr": wants_addr,
            "wants_cancel": wants_cancel,
            "missing_order_no": missing_order_no,
            "order_by": order_by,
            "addr_switch_note": addr_switch_note,
            "card_kind": order_card.CARD_KIND,
            "product_id": product.id if product else "",
            "product_title": product.title if product else "",
            "order_id": order.id if order else "",
            "order_status": order.status if order else "",
            "has_orders": bool(my_order_list),
            "steps_trace": [f"router:{route_info.get('source')}:{route_info.get('rawLabel', kind)}({route_info.get('confidence')})"],
        },
        runtime=CustomerRuntime(
            db=db,
            product=product,
            extra_products=extra_products,
            all_intents=all_intents,
            order=order,
            my_order_list=my_order_list,
            system_prompt=SYSTEM_PROMPT,
            policy_map=POLICY,
            social_reply_fn=_social_reply,
            clarify_reply_fn=_clarify_reply,
            answer_from_db_fn=_answer_from_db,
            answer_policy_fn=_answer_policy,
            fallback_reply_fn=_fallback_reply,
            product_facts_fn=_product_facts,
            orders_note_fn=_orders_note,
        ),
    )
    citations = list(graph_result.get("citations") or [])
    source = str(graph_result.get("source") or "fallback")
    answer = str(graph_result.get("reply") or "")
    card_kind = str(graph_result.get("card_kind") or order_card.CARD_KIND)
    cache_hit = bool(graph_result.get("cache_hit"))
    steps_trace = list(graph_result.get("steps_trace") or [])
    compliance_blocked = bool(graph_result.get("compliance_blocked"))

    ai_msg = ChatMessage(
        id=f"m-{uuid.uuid4().hex[:10]}",
        conversation_id=payload.conversationId,
        role="ai",
        content=answer,
        time=now,
        sentiment="",
        created_ms=now_ms + 1,
        meta=_meta_text(kind, source, citations),
    )
    # 订单类问答附一张订单卡：顾客不用回订单页找，客服端也看到同一份事实
    if order is not None and (card_kind == order_card.ADDRESS_CARD_KIND or kind in ("logistics", "aftersale")):
        card = (
            order_card.address_card(order)
            if card_kind == order_card.ADDRESS_CARD_KIND
            else order_card.order_card(order)
        )
        order_card.with_card(ai_msg, card, card_kind)
    db.add(ai_msg)
    db.commit()
    return ok(
        {
            "user": _out(user_msg),
            "ai": _out(ai_msg),
            "citations": citations,
            "intent": kind,
            "source": source,
            "sourceLabel": SOURCE_LABEL.get(source, source),
            "generated": source.endswith("+llm"),
            "productId": product.id if product else "",
            "orderId": order.id if order else "",
            "orderMatchedBy": order_by,
            "cacheHit": cache_hit,
            "complianceBlocked": compliance_blocked,
            "stepsTrace": steps_trace,
        },
        request,
    )


@router.post("/send/stream")
async def send_chat_stream(payload: ChatSendIn, request: Request, db: Session = Depends(get_db)):
    """客服标准 SSE 流式接口（供 Web/H5 端逐字打字机消费，原 `/send` 保持 100% 兼容）。"""
    question = (payload.content or "").strip()
    if not question:
        raise ApiError("消息不能为空", 40041, 400)

    async def event_gen():
        try:
            route_info = intent.detect_hybrid(question)
            yield f"event: router\ndata: {json.dumps(route_info, ensure_ascii=False)}\n\n"
            resp_obj = await send_message(payload, request, db)
            body = json.loads(resp_obj.body.decode("utf-8")) if hasattr(resp_obj, "body") else resp_obj
            data = body.get("data") or {}
            citations = data.get("citations") or []
            if citations:
                yield f"event: citations\ndata: {json.dumps({'citations': citations}, ensure_ascii=False)}\n\n"
            ai = data.get("ai") or {}
            text = str(ai.get("content") or "")
            for i in range(0, len(text), 4):
                yield f"event: token\ndata: {json.dumps({'delta': text[i:i+4]}, ensure_ascii=False)}\n\n"
                await asyncio.sleep(0.012)
            yield f"event: done\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            yield f"event: error\ndata: {json.dumps({'message': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _answer_from_db(kind: str, p: Product) -> str:
    """库存/价格/规格兜底：直接读 products 表，每个数字都能在库里查到。"""
    if kind == "stock":
        if p.stock <= 0:
            return f"{p.title} 现在是缺货状态，暂时拍不了。可以转人工登记到货通知，到货我第一时间提醒你。"
        tail = "库存不多，想要的话建议尽快下单。" if p.stock < 20 else "现货充足，今天下单可以按正常时效发出。"
        return f"{p.title} 还有 {p.stock} 件，售价 {p.price:g} 元。{tail}"
    if kind == "price":
        return f"{p.title} 售价 {p.price:g} 元（{p.platform} 渠道），当前库存 {p.stock} 件。"
    desc = p.description.strip() if getattr(p, "description", "") else ""
    if desc:
        return f"{p.title}：{desc}"
    return (
        f"{p.title} 的详细参数还没录进商品档案，我只能确认售价 {p.price:g} 元、"
        f"库存 {p.stock} 件。具体规格我帮你转人工确认。"
    )


def _answer_policy(kind: str, order: Order | None = None) -> str:
    if kind == "logistics":
        if order is not None:
            if order.logistics:
                return f"你的订单 {order.id} 已经发出，物流单号 {order.logistics}，可以在「订单与售后」页点进去看实时轨迹。"
            return f"你的订单 {order.id} 当前是「{order.status}」状态，还没有物流单号。现货商品 48 小时内发出，发出后单号会同步到订单详情。"
        return "现货商品 48 小时内发出，发货后可以在「订单与售后」页对应订单里看到物流单号。如果你把订单号发我，我直接帮你查这一单到哪了。"
    return "支持 7 天无理由退换，商品不影响二次销售就行；质量问题来回运费我们承担，退款原路退回，审核通过后 1-3 个工作日到账。要办的话在「订单与售后」页对应订单点售后就能提交。"


def _fallback_reply(hits: list[dict]) -> str:
    return f"按店铺资料：{hits[0]['text'][:100]}。还需要确认细节的话，我可以帮你转人工。"


@router.get("/config")
def chat_config(request: Request):
    """客服能力探测：前端要能明确显示「是不是大模型在答」，而不是猜。"""
    from app.config import settings

    return ok(
        {
            "llm": {
                "configured": llm.is_configured(),
                "model": settings.LLM_MODEL,
                "baseUrl": settings.LLM_BASE_URL,
                "note": (
                    "已接入大模型：寒暄、知识问答、政策与库存问答都会由模型组织语言"
                    if llm.is_configured()
                    else "未配置 LLM_API_KEY，当前只能用模板与知识库原文作答"
                ),
            },
            "vector": {
                "degraded": bool(vectorstore.last_error),
                "error": vectorstore.last_error,
            },
            "intents": ["social", "stock", "price", "spec", "logistics", "aftersale", "knowledge"],
            "sources": [{"value": k, "label": v} for k, v in SOURCE_LABEL.items()],
            "orchestration": customer_topology(),
            "reranker": reranker.status(),
            "semanticCache": semantic_cache.stats(),
            "memory": memory.stats(),
        },
        request,
    )


@router.get("/sentiment")
def sentiment_overview(
    request: Request,
    conversationId: str = Query("default"),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ChatMessage.sentiment, func.count(ChatMessage.id))
        .filter(ChatMessage.role == "user", ChatMessage.conversation_id == conversationId)
        .group_by(ChatMessage.sentiment)
        .all()
    )
    counts = {(r[0] or "中性"): r[1] for r in rows}
    total = sum(counts.values()) or 1

    # 高频词：真实统计用户消息里的领域词，替换掉之前写死的那 6 个标签
    texts = [
        r[0]
        for r in db.query(ChatMessage.content)
        .filter(ChatMessage.role == "user", ChatMessage.conversation_id == conversationId)
        .all()
    ]
    return ok(
        {
            "counts": counts,
            "negativeRate": round(counts.get("负向", 0) / total, 3),
            "total": total,
            "keywords": top_keywords(texts),
            "negativeSamples": negative_samples(db, conversationId),
        },
        request,
    )


def negative_samples(db: Session, conversation_id: str, limit: int = 5) -> list[dict]:
    """负向用户消息样本：客服页要能一眼看到「谁在骂、骂什么」。"""
    rows = (
        db.query(ChatMessage)
        .filter(
            ChatMessage.role == "user",
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.sentiment == "负向",
        )
        .order_by(ChatMessage.created_at.desc(), ChatMessage.created_ms.desc())
        .limit(limit)
        .all()
    )
    return [{"id": m.id, "content": m.content, "time": m.time} for m in rows]


def _meta_text(kind: str, source: str, citations: list[dict]) -> str:
    """回答依据说明：让人能看出这条答案是从库里查的、还是从知识库召回的。"""
    label = SOURCE_LABEL.get(source, source)
    parts = [f"意图 {kind} · 来源 {label}"]
    if citations:
        parts.append(
            "依据：" + "、".join(f"{c['title']}（向量 {c.get('vectorScore', c['score']):.2f}）" for c in citations[:3])
        )
    return "　|　".join(parts)[:500]


STOP_WORDS = {
    "什么", "怎么", "这个", "那个", "可以", "是不", "不是", "没有", "还有", "多少",
    "一下", "我们", "你们", "请问", "麻烦", "谢谢", "的话", "了吗", "不能", "不会",
}


# 领域词表：品类词 + 咨询意图词。
# 中文没有分词器时，滑动窗口一定会切出「营椅能 / 承重多」这类碎片，
# 所以这里改成「只统计词表里的词」，输出干净、可解释，也不会有碎片。
DOMAIN_WORDS = (
    # 品类（对应库里 9 个商品）
    "露营椅", "折叠椅", "保温杯", "水杯", "袖套", "防晒", "切菜", "饮水机", "双肩包",
    "通勤包", "乳胶枕", "餐具", "音箱", "蓝牙",
    # 咨询意图
    "库存", "有货", "缺货", "价格", "多少钱", "优惠", "尺寸", "重量", "容量", "材质",
    "承重", "质量", "发货", "物流", "快递", "退款", "退货", "售后", "发票", "正品",
)


def top_keywords(texts: list[str], limit: int = 8) -> list[dict]:
    """统计用户消息里命中的领域词频次。

    只统计 DOMAIN_WORDS 里的词：没有分词器的情况下，任何 n-gram 滑窗
    都会把「露营椅能承重」切出「营椅能、椅能承」这种碎片，反而更看不懂。
    """
    counter: dict[str, int] = {}
    for text in texts:
        cleaned = re.sub(r"[^\w\u4e00-\u9fff]", "", text or "")
        if not cleaned:
            continue
        for word in DOMAIN_WORDS:
            hit = cleaned.count(word)
            if hit:
                counter[word] = counter.get(word, 0) + hit
    ranked = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return [{"word": w, "count": c} for w, c in ranked]


@router.delete("/messages")
def clear_messages(
    request: Request,
    conversationId: str = Query("default"),
    db: Session = Depends(get_db),
):
    """清空一个会话的全部消息（含种子演示消息），便于从干净状态复测。"""
    n = (
        db.query(ChatMessage)
        .filter(ChatMessage.conversation_id == conversationId)
        .delete(synchronize_session=False)
    )
    db.commit()
    memory.clear_summary(conversationId)
    return ok({"deleted": int(n)}, request)


@router.post("/handoff")
def handoff(
    request: Request,
    conversationId: str = Query("default"),
    clientId: str = Query(""),
    reason: str = Query(""),
    db: Session = Depends(get_db),
):
    """用户主动转人工：切状态机到 waiting，AI 立即停止自动回复。幂等。"""
    try:
        result = conv.handoff(db, conversationId, reason)
        conv.ensure(db, conversationId, clientId)
        db.commit()
        return ok({**result, "conversationId": conversationId}, request)
    except conv.ConversationError as exc:
        db.rollback()
        raise _agent_error(exc) from exc
