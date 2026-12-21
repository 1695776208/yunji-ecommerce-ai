"""顾客身份核验：用下单手机号把「找不回的订单」认领到当前账号。

为什么需要这一层：
    小程序的用户标识是设备级 clientId（存在本地 storage）。清缓存、换手机、
    重新导入开发者工具都会生成新的 clientId，订单就落在旧账号下——
    顾客明明下过单，客服这边却看到「0 单」，AI 也只能回「没查到」。
    真实电商的做法是**核身**：顾客报下单手机号，核对一致后把这笔订单关联到当前账号。

安全边界（宁可少认领，不可认错人）：
1. 只认「订单收货手机号」完全相等，不做模糊匹配、不做尾号匹配；
2. 已属于当前账号的订单不改动，只统计；
3. 一次只认领该手机号名下的订单，并把认领结果写成会话系统消息，双方可追溯；
4. 手机号在话术里脱敏展示（191****0935），日志与会话里都不落全量号码。
"""
from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from app.models import Order

# 大陆手机号：1 开头 11 位。前后不能贴着别的数字，避免从订单号里误抠
MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")


def extract_mobile(text: str) -> str:
    """从顾客消息里抠手机号，抠不到返回空串。"""
    m = MOBILE_RE.search(text or "")
    return m.group(1) if m else ""


def mask_phone(phone: str) -> str:
    s = (phone or "").strip()
    if len(s) < 7:
        return s
    return f"{s[:3]}****{s[-4:]}"


def _address_phone(order: Order) -> str:
    try:
        addr = json.loads(order.address or "{}")
    except (TypeError, json.JSONDecodeError):
        return ""
    if not isinstance(addr, dict):
        return ""
    return str(addr.get("phone") or "").strip()


def orders_by_phone(
    db: Session, phone: str, limit: int = 20, exclude_client: str = ""
) -> list[Order]:
    """按收货手机号找订单。

    `exclude_client` 用于坐席端「哪些还没关联到这位顾客」的场景；
    为空时返回全部命中订单，供客服判断归属。
    """
    key = (phone or "").strip()
    if not MOBILE_RE.fullmatch(key):
        return []
    # 先用 LIKE 缩小范围（address 是 JSON 文本），再逐条比对解析后的字段，
    # 避免 1917344093 这类前缀误命中。
    rows = (
        db.query(Order)
        .filter(Order.address.like(f"%{key}%"))
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(200)
        .all()
    )
    hits = [o for o in rows if _address_phone(o) == key]
    if exclude_client:
        hits = [o for o in hits if (o.client_id or "") != exclude_client]
    return hits[: min(max(limit, 1), 50)]


def claim_orders(db: Session, client_id: str, phone: str) -> dict:
    """把该手机号名下的订单关联到当前 clientId。返回认领明细，不做隐式写库提交。"""
    cid = (client_id or "").strip()
    key = (phone or "").strip()
    if not cid:
        raise ValueError("缺少 clientId")
    if not MOBILE_RE.fullmatch(key):
        raise ValueError("手机号格式不正确")

    matched = orders_by_phone(db, key, limit=50)
    mine = [o for o in matched if (o.client_id or "") == cid]
    claimed: list[Order] = []
    for o in matched:
        if (o.client_id or "") == cid:
            continue
        # 空归属（早期下单没带 clientId）也一并认领：手机号能对上就是这位顾客的单
        o.client_id = cid[:64]
        claimed.append(o)
    return {
        "phone": mask_phone(key),
        "matched": len(matched),
        "claimed": claimed,
        "alreadyMine": mine,
    }
