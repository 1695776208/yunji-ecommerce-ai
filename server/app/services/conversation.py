"""会话状态机：AI → waiting → human → AI/closed。

并发安全靠**条件 UPDATE**而不是先读后写：
- claim：UPDATE ... WHERE status='waiting' AND assignee=''，rows==1 才算抢到；
- release：UPDATE ... WHERE assignee=:agent，rows==1 才算有权移交；
两个坐席同时点接入时，数据库只会让一个成功，另一个收到「已被接入」。

所有状态变更都写一条 system 消息进会话，用户端轮询能看到完整轨迹。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.models import ChatConversation, ChatMessage

STATUS_AI = "ai"
STATUS_WAITING = "waiting"
STATUS_HUMAN = "human"
STATUS_CLOSED = "closed"

VALID_STATUS = {STATUS_AI, STATUS_WAITING, STATUS_HUMAN, STATUS_CLOSED}

# 还能改收货地址的状态：货还没发出去。坐席代改与顾客自助改共用这一份，
# 避免两边各写一套判断后出现「客服能改、顾客不能改」的口径分裂。
ADDRESS_EDITABLE = {"待付款", "已付款"}


class ConversationError(Exception):
    def __init__(self, message: str, code: int = 40901, status: int = 409):
        self.message = message
        self.code = code
        self.status = status
        super().__init__(message)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _system_message(db: Session, conversation_id: str, content: str) -> ChatMessage:
    msg = ChatMessage(
        id=f"m-{uuid.uuid4().hex[:10]}",
        conversation_id=conversation_id,
        role="system",
        content=content,
        time=_now(),
        created_ms=int(time.time() * 1000),
        is_read=1,
        meta="系统提示",
    )
    db.add(msg)
    return msg


def add_system_message(db: Session, conversation_id: str, content: str) -> ChatMessage:
    """对外公开的系统消息入口：写会话轨迹，同时刷新会话摘要。

    坐席改地址、代发货这类「客服替顾客做了什么」的动作都走这里，
    顾客端轮询立刻能看到，不靠客服自己再打一遍字。
    """
    msg = _system_message(db, conversation_id, content)
    touch(db, conversation_id, content, "system")
    return msg


def ensure(db: Session, conversation_id: str, client_id: str = "") -> ChatConversation:
    """取会话，不存在则建。任何消息入口都先过这里。"""
    row = db.get(ChatConversation, conversation_id)
    if row is not None:
        if client_id and not row.client_id:
            row.client_id = client_id[:64]
            db.flush()
        return row
    row = ChatConversation(id=conversation_id[:64], client_id=client_id[:64], status=STATUS_AI)
    db.add(row)
    db.flush()
    return row


def status_of(db: Session, conversation_id: str) -> str:
    row = db.get(ChatConversation, conversation_id)
    return row.status if row else STATUS_AI


def is_ai_mode(db: Session, conversation_id: str) -> bool:
    """只有 ai 状态才允许 AI 自动回复；waiting/human/closed 都不许。"""
    return status_of(db, conversation_id) == STATUS_AI


def touch(
    db: Session,
    conversation_id: str,
    message: str,
    role: str,
    unread_delta: int = 0,
) -> None:
    """更新会话摘要与未读；消息正文由调用方落库。"""
    row = ensure(db, conversation_id)
    row.last_message = (message or "")[:255]
    row.last_role = role
    if unread_delta:
        row.unread = max(0, int(row.unread or 0) + unread_delta)
    db.flush()


def handoff(db: Session, conversation_id: str, reason: str = "") -> dict:
    """用户/AI 转人工：ai → waiting。已是 waiting/human 时幂等返回当前状态。"""
    row = ensure(db, conversation_id)
    if row.status in (STATUS_WAITING, STATUS_HUMAN):
        return {"status": row.status, "changed": False, "assignee": row.assignee}
    if row.status == STATUS_CLOSED:
        row.status = STATUS_WAITING
        row.assignee = ""
        row.released_at = ""
    else:
        row.status = STATUS_WAITING
    row.handoff_reason = (reason or "")[:255]
    row.unread = 0  # 转人工后等坐席接入，接入时再重置未读
    _system_message(db, conversation_id, "已转人工，客服正在赶来，请稍候。")
    db.flush()
    return {"status": row.status, "changed": True, "assignee": ""}


def claim(db: Session, conversation_id: str, agent: str) -> dict:
    """坐席抢单：waiting → human，条件 UPDATE 保证独占。"""
    row = db.get(ChatConversation, conversation_id)
    if row is None:
        raise ConversationError("会话不存在或已结束", code=40401, status=404)
    if row.status == STATUS_HUMAN and row.assignee == agent:
        return {"status": row.status, "assignee": agent, "changed": False}
    if row.status == STATUS_HUMAN:
        raise ConversationError(f"会话已由 {row.assignee or '其他坐席'} 接入，不能重复接管")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 条件 UPDATE：只认 waiting 且无人接管的会话，杜绝并发抢单
    result = db.execute(
        text(
            "UPDATE chat_conversations SET status=:human, assignee=:agent, "
            "claimed_at=:now, unread=0 WHERE id=:cid AND status=:waiting AND assignee=''"
        ),
        {"human": STATUS_HUMAN, "agent": agent, "now": now, "cid": conversation_id, "waiting": STATUS_WAITING},
    )
    if result.rowcount != 1:
        db.rollback()
        current = db.get(ChatConversation, conversation_id)
        raise ConversationError(
            f"接入失败：会话当前状态为 {current.status if current else '未知'}，请刷新后重试"
        )
    db.expire(row)
    _system_message(db, conversation_id, f"{agent} 已接入会话，接下来由人工为你服务。")
    db.flush()
    return {"status": STATUS_HUMAN, "assignee": agent, "changed": True}


def agent_reply(db: Session, conversation_id: str, agent: str, content: str) -> ChatMessage:
    """坐席回复：必须是该会话的接管人，且状态为 human。"""
    row = db.get(ChatConversation, conversation_id)
    if row is None or row.status != STATUS_HUMAN or row.assignee != agent:
        raise ConversationError("你不是该会话的接管坐席，无权回复", code=40306, status=403)
    msg = ChatMessage(
        id=f"m-{uuid.uuid4().hex[:10]}",
        conversation_id=conversation_id,
        role="agent",
        content=content,
        time=_now(),
        created_ms=int(time.time() * 1000),
        is_read=1,
        meta=f"人工坐席 {agent}",
    )
    db.add(msg)
    touch(db, conversation_id, content, "agent")
    return msg


def release_to_ai(db: Session, conversation_id: str, agent: str, note: str = "") -> dict:
    """移交回 AI：human → ai，只有接管坐席能操作。"""
    row = db.get(ChatConversation, conversation_id)
    if row is None or row.status != STATUS_HUMAN or row.assignee != agent:
        raise ConversationError("你不是该会话的接管坐席，无权移交", code=40306, status=403)
    result = db.execute(
        text(
            "UPDATE chat_conversations SET status=:ai, assignee='', released_at=:now "
            "WHERE id=:cid AND assignee=:agent AND status=:human"
        ),
        {"ai": STATUS_AI, "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "cid": conversation_id, "agent": agent, "human": STATUS_HUMAN},
    )
    if result.rowcount != 1:
        db.rollback()
        raise ConversationError("移交失败，请刷新后重试")
    db.expire(row)
    tail = f"（处理说明：{note[:80]}）" if note else ""
    _system_message(db, conversation_id, f"{agent} 已处理完成，会话交回智能客服继续服务。{tail}")
    db.flush()
    return {"status": STATUS_AI, "assignee": "", "changed": True}


def close(db: Session, conversation_id: str, agent: str) -> dict:
    """结束会话：human → closed，不再自动回复也不再接入。"""
    row = db.get(ChatConversation, conversation_id)
    if row is None or row.status != STATUS_HUMAN or row.assignee != agent:
        raise ConversationError("你不是该会话的接管坐席，无权结束", code=40306, status=403)
    row.status = STATUS_CLOSED
    row.assignee = ""
    row.released_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _system_message(db, conversation_id, "本次人工服务已结束，如需帮助请重新发起咨询。")
    db.flush()
    return {"status": STATUS_CLOSED, "changed": True}


def list_conversations(db: Session, status: str = "", limit: int = 50) -> list[dict]:
    """坐席工作台会话列表：负向情绪优先、再按未读、更新时间倒序。

    顾客已经在骂的会话要排在最前面，坐席不该翻到第三屏才看到。
    情绪取该会话最后一条顾客消息的判定结果（判定在消息落库时已算好，这里不重算）。
    """
    query = db.query(ChatConversation)
    if status in VALID_STATUS:
        query = query.filter(ChatConversation.status == status)
    rows = (
        query.order_by(
            ChatConversation.unread.desc(), ChatConversation.updated_at.desc()
        )
        .limit(min(max(limit, 1), 200))
        .all()
    )

    # 一次性取这些会话里最后一条顾客消息的情绪，避免逐条子查询
    ids = [r.id for r in rows]
    last_sentiment: dict[str, str] = {}
    if ids:
        sub = (
            db.query(
                ChatMessage.conversation_id,
                ChatMessage.sentiment,
                func.max(ChatMessage.created_ms).label("mx"),
            )
            .filter(ChatMessage.conversation_id.in_(ids), ChatMessage.role == "user")
            .group_by(ChatMessage.conversation_id)
            .all()
        )
        for cid, _sent, _mx in sub:
            row = (
                db.query(ChatMessage.sentiment)
                .filter(
                    ChatMessage.conversation_id == cid,
                    ChatMessage.role == "user",
                )
                .order_by(ChatMessage.created_ms.desc(), ChatMessage.id.desc())
                .first()
            )
            last_sentiment[cid] = (row[0] if row else "") or ""

    items = []
    for r in rows:
        senti = last_sentiment.get(r.id, "")
        items.append(
            {
                "id": r.id,
                "clientId": r.client_id,
                "status": r.status,
                "assignee": r.assignee or "",
                "unread": int(r.unread or 0),
                "lastMessage": r.last_message or "",
                "lastRole": r.last_role or "",
                "handoffReason": r.handoff_reason or "",
                "claimedAt": r.claimed_at or "",
                "sentiment": senti,
                "updatedAt": r.updated_at.strftime("%Y-%m-%d %H:%M:%S") if r.updated_at else "",
            }
        )
    # 负向排最前；同样情绪时保持原有未读/时间顺序（sort 稳定）
    items.sort(key=lambda x: 0 if x["sentiment"] == "负向" else 1)
    return items


def summary(db: Session) -> dict:
    """工作台顶部计数。"""
    counts = {s: 0 for s in VALID_STATUS}
    for (st, n) in db.query(ChatConversation.status, text("COUNT(*)")).group_by(ChatConversation.status).all():
        counts[st] = int(n)
    return {"counts": counts, "total": sum(counts.values())}
