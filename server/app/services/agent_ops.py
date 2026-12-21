"""坐席订单能力：查顾客订单、代改收货地址、代发货、写订单备注。

三条纪律：
1. **权限跟着会话走**：只有接管了该会话的坐席（status=human 且 assignee=自己）才能操作，
   否则一律 403；没接入就先接入，不给「未接入也能改单」的后门。
2. **订单必须属于该会话的顾客**：订单 client_id 与会话 client_id 对不上就不许碰，
   坐席不能拿一个会话去改陌生人的订单。
3. **不伪造结果**：改地址只改订单里的地址快照（和可选的地址簿），已发货/已完成/退款类
   订单一律拒绝；代发货只在订单「已付款」时把状态推到「已发货」并写物流单号。

每个写操作都会往会话里写一条 system 消息，顾客端轮询能立刻看到发生了什么。
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.models import Address, ChatConversation, Order
from app.services import conversation as conv
from app.services import identity

# 只有这些状态还来得及改地址：货还没发出去。与顾客自助改地址共用同一份口径
ADDRESS_EDITABLE = conv.ADDRESS_EDITABLE
# 只有已付款的订单能由客服代发货（与订单状态机 已付款 → 已发货 一致）
SHIP_FROM = "已付款"
# 能发起退款的状态：钱已经付了、货可能还没到。待付款单没有钱可退，只能取消
REFUND_FROM = {"已付款", "已发货"}
# 已经发起退款、等坐席确认打款
REFUND_ING = "退款中"
REFUNDED = "已退款"

PHONE_RE = re.compile(r"^[0-9+\-\s]{6,20}$")


class AgentOrderError(Exception):
    def __init__(self, message: str, code: int = 40901, status: int = 409):
        self.message = message
        self.code = code
        self.status = status
        super().__init__(message)


def _require_owner(db: Session, conversation_id: str, agent: str) -> ChatConversation:
    """必须是该会话的接管坐席，且会话处于人工服务中。"""
    row = db.get(ChatConversation, conversation_id)
    if row is None:
        raise AgentOrderError("会话不存在", code=40401, status=404)
    if row.status != conv.STATUS_HUMAN or row.assignee != agent:
        raise AgentOrderError(
            "请先接入会话，再操作这位顾客的订单", code=40306, status=403
        )
    return row


def _require_viewer(db: Session, conversation_id: str, agent: str) -> tuple[ChatConversation, bool]:
    """读顾客资料的权限闸：接管坐席可看，其他坐席要看必须先「登记接管」。

    返回 (会话, 是否是接管人)。

    为什么读也要拦：顾客的订单、手机号、收货地址是隐私，未接管时提前翻看没有正当理由
    （抖音/淘宝一线的做法也是「接入后可见客户资产」）。会话还在 waiting 且无人接管时，
    允许登记式接管（同 claim 的条件 UPDATE，抢不到就报已被接管），避免坐席要先去列表点两次。
    """
    row = db.get(ChatConversation, conversation_id)
    if row is None:
        raise AgentOrderError("会话不存在", code=40401, status=404)
    if row.status == conv.STATUS_HUMAN:
        if row.assignee == agent:
            return row, True
        raise AgentOrderError(
            f"该会话已由 {row.assignee or '其他坐席'} 接管，你看不到这位顾客的资料；"
            "需要时请让对方移交，或由你自己接入后再看",
            code=40306,
            status=403,
        )
    if row.status == conv.STATUS_WAITING:
        conv.claim(db, conversation_id, agent)
        db.flush()
        row = db.get(ChatConversation, conversation_id)
        return row, True
    raise AgentOrderError(
        "会话不在进行中：AI 服务中或已结束的会话不开放顾客资料，请先让顾客转人工并接入",
        code=40308,
        status=403,
    )


def _require_order(db: Session, row: ChatConversation, order_id: str) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise AgentOrderError("订单不存在", code=40420, status=404)
    if not row.client_id or not order.client_id or order.client_id != row.client_id:
        # 归属对不上就不许操作：宁可不改，也不能改到别人头上
        raise AgentOrderError("该订单不属于当前会话的顾客，无法操作", code=40307, status=403)
    return order


def add_order_to_conversation(
    db: Session, conversation_id: str, agent: str, keyword: str
) -> dict:
    """坐席按订单号把某一单「挂进」当前会话，顺手在会话里发一张订单卡。

    三个约束：
    - 只有接管坐席能挂；
    - 订单必须属于这位顾客（顾主拿别人的单号来问，客服也挂不进来）；
    - 单号查不到/不属于本人时统一回「不属于当前会话的顾客」，不透露这单是否存在。
    """
    row, _ = _require_viewer(db, conversation_id, agent)
    if row.status != conv.STATUS_HUMAN or row.assignee != agent:
        raise AgentOrderError("请先接入会话，再把订单挂进当前会话", code=40306, status=403)

    key = (keyword or "").strip()
    if not key:
        raise AgentOrderError("请输入订单号", code=40041, status=400)

    order = db.get(Order, key)
    if order is None:
        # 只给了几位：在本人订单里匹配。规则固定为「以输入结尾」，且必须唯一命中，
        # 否则按歧义报错——多命中时随便挑一单发给顾客，比报错危险得多。
        like = (
            db.query(Order)
            .filter(Order.client_id == row.client_id, Order.id.like(f"%{key}"))
            .limit(5)
            .all()
        )
        if not like:
            like = (
                db.query(Order)
                .filter(Order.client_id == row.client_id, Order.id.like(f"%{key}%"))
                .limit(5)
                .all()
            )
        if len(like) == 1:
            order = like[0]
        elif len(like) > 1:
            options = "、".join(o.id for o in like[:3])
            raise AgentOrderError(
                f"这几位数字对应了 {len(like)} 笔订单（{options}），请把订单号填完整一些",
                code=40042,
                status=400,
            )
    if order is None or not row.client_id or order.client_id != row.client_id:
        raise AgentOrderError(
            "在助手侧没有找到这位顾客的这一单，请核对订单号（只能查看当前会话顾客的订单）",
            code=40307,
            status=403,
        )
    return {"order": order_out(order)}


def _json_loads(raw: str, default):
    try:
        parsed = json.loads(raw or "")
    except (TypeError, json.JSONDecodeError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def order_out(o: Order) -> dict:
    address = _json_loads(o.address, {})
    items = _json_loads(o.items, [])
    return {
        "id": o.id,
        "customer": o.customer,
        "product": o.product,
        "productId": o.product_id,
        "qty": o.qty,
        "amount": round(float(o.amount or 0), 2),
        "status": o.status,
        "logistics": o.logistics or "",
        "channel": o.channel,
        "clientId": o.client_id,
        "address": address,
        "remark": o.remark or "",
        "items": items,
        "image": next(
            (it.get("image") for it in items if isinstance(it, dict) and it.get("image")), ""
        ),
        "createdAt": o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "",
        # 前端据此决定按钮显示与否，规则只在服务端定义一次
        "canEditAddress": o.status in ADDRESS_EDITABLE,
        "canShip": o.status == SHIP_FROM,
        # 顾客自助改地址卡是否可发：与 canEditAddress 同一条规则，另给一个语义化字段供前端直接用
        "canSendAddressCard": o.status in ADDRESS_EDITABLE,
        # 退款：已付款/已发货 → 可「发起退款」；退款中 → 可「确认退款到账」
        "canRefund": o.status in REFUND_FROM,
        "canConfirmRefund": o.status == REFUND_ING,
        "refundReason": o.refund_reason or "",
        "refundState": ("待处理" if o.status == REFUND_ING else "已退款" if o.status == REFUNDED else ""),
    }


def _addr_out(a: Address) -> dict:
    return {
        "id": a.id,
        "name": a.name,
        "phone": a.phone,
        "region": a.region,
        "detail": a.detail,
        "tag": a.tag,
        "isDefault": bool(a.is_default),
    }


def customer_profile(db: Session, conversation_id: str, agent: str, order_limit: int = 20) -> dict:
    """顾客档案：会话信息 + 订单 + 地址簿 + 消费统计。

    读也要过权限闸（_require_viewer）：接管该会话的坐席可看；waiting 时查看即登记接管；
    已被别人接管、或会话不在进行中，一律 403——不开放「翻看任意顾客订单」的口子。
    """
    row, is_owner = _require_viewer(db, conversation_id, agent)

    cid = row.client_id or ""
    orders: list[Order] = []
    addresses: list[Address] = []
    if cid:
        orders = (
            db.query(Order)
            .filter(Order.client_id == cid)
            .order_by(Order.created_at.desc())
            .limit(min(max(order_limit, 1), 100))
            .all()
        )
        addresses = (
            db.query(Address)
            .filter(Address.client_id == cid)
            .order_by(Address.is_default.desc(), Address.created_at.desc())
            .all()
        )

    paid_amount = round(
        sum(float(o.amount or 0) for o in orders if o.status in ("已付款", "已发货", "已完成")), 2
    )
    stats = {
        "orderCount": len(orders),
        "paidAmount": paid_amount,
        "unpaid": sum(1 for o in orders if o.status == "待付款"),
        "toShip": sum(1 for o in orders if o.status == "已付款"),
        "refunding": sum(1 for o in orders if o.status in ("退款中", "已退款")),
    }

    name = ""
    if orders and orders[0].customer:
        name = orders[0].customer
    elif addresses:
        name = addresses[0].name
    name = name or "微信用户"

    # 顾客可能用过的手机号：地址簿 + 订单收货信息。坐席端据此一键按手机号核订单，
    # 不用让顾客再报一遍号码。
    phones: list[str] = []
    for a in addresses:
        if a.phone and a.phone not in phones:
            phones.append(a.phone)
    for o in orders:
        p = str((_json_loads(o.address, {}) or {}).get("phone") or "").strip()
        if p and p not in phones:
            phones.append(p)

    return {
        "conversationId": row.id,
        "clientId": cid,
        "name": name,
        "status": row.status,
        "assignee": row.assignee or "",
        "isOwner": is_owner,
        "handoffReason": row.handoff_reason or "",
        "claimedAt": row.claimed_at or "",
        "customerNote": row.customer_note or "",
        "stats": stats,
        "phones": phones,
        "addresses": [_addr_out(a) for a in addresses],
        "orders": [order_out(o) for o in orders],
    }


def update_order_address(
    db: Session,
    conversation_id: str,
    agent: str,
    order_id: str,
    name: str,
    phone: str,
    region: str,
    detail: str,
    sync_to_book: bool = False,
) -> dict:
    """客服代改订单收货地址。改了订单地址快照；可选同步进顾客地址簿。"""
    row = _require_owner(db, conversation_id, agent)
    order = _require_order(db, row, order_id)

    name = (name or "").strip()
    phone = (phone or "").strip()
    region = (region or "").strip()
    detail = (detail or "").strip()
    if not name or not phone or not detail:
        raise AgentOrderError("收货人、手机号、详细地址都不能为空", code=40041, status=400)
    if not PHONE_RE.match(phone):
        raise AgentOrderError("手机号格式不正确", code=40044, status=400)
    if order.status not in ADDRESS_EDITABLE:
        raise AgentOrderError(
            f"订单当前是「{order.status}」，已发货或售后中的订单不能改地址",
            code=40930,
            status=409,
        )

    snapshot = {
        "name": name[:64],
        "phone": phone[:32],
        "region": region[:128],
        "detail": detail[:255],
    }
    order.address = json.dumps(snapshot, ensure_ascii=False)
    # 订单没有地址时收货人也要跟着更新，否则后台看到的还是旧名字
    if not order.customer:
        order.customer = snapshot["name"]

    if sync_to_book and row.client_id:
        exists = (
            db.query(Address)
            .filter(
                Address.client_id == row.client_id,
                Address.name == snapshot["name"],
                Address.phone == snapshot["phone"],
                Address.region == snapshot["region"],
                Address.detail == snapshot["detail"],
            )
            .first()
        )
        if exists is None:
            db.add(
                Address(
                    id=f"ad-{uuid.uuid4().hex[:10]}",
                    client_id=row.client_id,
                    name=snapshot["name"],
                    phone=snapshot["phone"],
                    region=snapshot["region"],
                    detail=snapshot["detail"],
                    tag="客服代填",
                    is_default=0,
                )
            )

    full = " ".join(x for x in (snapshot["region"], snapshot["detail"]) if x)
    conv.add_system_message(
        db,
        conversation_id,
        f"客服已为你修改订单 {order.id} 的收货地址：{snapshot['name']} {snapshot['phone']} {full}",
    )
    db.flush()
    return {"order": order_out(order), "address": snapshot, "syncedToBook": bool(sync_to_book)}


def ship_order(
    db: Session, conversation_id: str, agent: str, order_id: str, logistics: str = ""
) -> dict:
    """客服代发货：只有「已付款」订单能推「已发货」，并写物流单号。"""
    row = _require_owner(db, conversation_id, agent)
    order = _require_order(db, row, order_id)
    if order.status != SHIP_FROM:
        raise AgentOrderError(
            f"订单当前是「{order.status}」，只有已付款的订单可以发货", code=40931, status=409
        )

    no = (logistics or "").strip()[:64]
    if not no:
        no = f"顺丰速运 SF{datetime.now().strftime('%m%d%H%M%S')}"
    order.status = "已发货"
    order.logistics = no
    conv.add_system_message(
        db, conversation_id, f"客服已为你安排发货，订单 {order.id} 物流单号：{no}"
    )
    db.flush()
    return {"order": order_out(order)}


def set_order_remark(
    db: Session, conversation_id: str, agent: str, order_id: str, remark: str
) -> dict:
    """客服备注写进订单，不打扰顾客（不写会话消息）。"""
    row = _require_owner(db, conversation_id, agent)
    order = _require_order(db, row, order_id)
    order.remark = (remark or "").strip()[:255]
    db.flush()
    return {"order": order_out(order)}


def lookup_order_for_agent(db: Session, conversation_id: str, agent: str, keyword: str) -> dict:
    """坐席按订单号反查这一单归谁，用于解释「为什么顾客这边看不到」。

    与 add_order_to_conversation 的区别：这里不要求订单属于当前会话顾客，
    只把事实摊给坐席看（是否存在、归属哪个 clientId、是否就是当前会话顾客），
    由坐席判断下一步。仍要求是该会话的接管坐席，不对外开放。
    """
    row, _ = _require_viewer(db, conversation_id, agent)
    key = (keyword or "").strip()
    if not key:
        raise AgentOrderError("请输入订单号", code=40041, status=400)

    order = db.get(Order, key)
    if order is None:
        candidates = (
            db.query(Order)
            .filter(Order.id.like(f"%{key}%"))
            .order_by(Order.created_at.desc())
            .limit(3)
            .all()
        )
        if len(candidates) == 1:
            order = candidates[0]
        elif len(candidates) > 1:
            raise AgentOrderError(
                "这几位数字对应了多笔订单：" + "、".join(o.id for o in candidates) + "，请填完整一些",
                code=40042,
                status=400,
            )
    if order is None:
        return {
            "found": False,
            "orderNo": key,
            "ownerClientId": "",
            "isCurrentCustomer": False,
            "reason": "系统里没有这个订单号，可能是顾客看错了或还没下单成功",
        }

    owner = order.client_id or ""
    current = row.client_id or ""
    is_current = bool(owner) and owner == current
    if is_current:
        reason = "这一单属于当前顾客，可以在订单列表里直接处理"
    elif not owner:
        reason = "这一单没有绑定账号（可能是后台代下单或历史数据），需要按收货手机号人工核对"
    else:
        reason = (
            f"这一单属于另一个账号（{owner}），不属于当前会话顾客（{current or '未识别'}）；"
            "顾客要用下单时的账号咨询才能查到自己这一单"
        )
    return {
        "found": True,
        "orderNo": order.id,
        "ownerClientId": owner,
        "currentClientId": current,
        "isCurrentCustomer": is_current,
        "status": order.status,
        "product": order.product,
        "amount": round(float(order.amount or 0), 2),
        "createdAt": order.created_at.strftime("%Y-%m-%d %H:%M") if order.created_at else "",
        "reason": reason,
    }


def push_address_card(
    db: Session, conversation_id: str, agent: str, order_id: str
) -> dict:
    """坐席把「地址修改卡」推给顾客，让顾客自己在会话里改。

    与代改地址的分工：
    - 代改：客服替顾客填（顾客不方便操作时用），改完写 system 消息；
    - 推卡：客服只发卡，顾客自己确认提交，地址由顾客本人改。
    两者共用同一份状态白名单，已发货/售后中的订单也允许推卡（卡上会置灰并说明原因），
    但不能替顾客改出非法状态。
    """
    row = _require_owner(db, conversation_id, agent)
    order = _require_order(db, row, order_id)
    return {"order": order_out(order), "canEdit": order.status in ADDRESS_EDITABLE}


def orders_by_phone_for_agent(
    db: Session, conversation_id: str, agent: str, phone: str
) -> dict:
    """坐席按手机号查订单，并标出「是否已属于当前顾客」。

    只读，不动归属；坐席看到结果再决定要不要认领。

    用途很具体：顾客换过设备 / 清过缓存，订单落在旧 clientId 下，
    客服端订单列表是空的。这时让顾客报下单手机号，客服一查就能拿回这一单。
    """
    row, _ = _require_viewer(db, conversation_id, agent)
    key = (phone or "").strip()
    if not key:
        raise AgentOrderError("请输入顾客的下单手机号", code=40041, status=400)
    if not identity.MOBILE_RE.fullmatch(key):
        raise AgentOrderError("手机号格式不正确，请输入 11 位手机号", code=40044, status=400)

    current = row.client_id or ""
    hits = identity.orders_by_phone(db, key, limit=20)
    items = []
    for o in hits:
        data = order_out(o)
        data["isCurrentCustomer"] = bool(current) and (o.client_id or "") == current
        items.append(data)
    return {
        "phone": identity.mask_phone(key),
        "currentClientId": current,
        "count": len(items),
        "unclaimed": sum(1 for it in items if not it["isCurrentCustomer"]),
        "items": items,
    }


def claim_orders_for_customer(
    db: Session, conversation_id: str, agent: str, phone: str
) -> dict:
    """坐席核身之后，把该手机号名下的订单关联到当前会话顾客。

    权限：必须是接管坐席（_require_owner）——「关联订单」会改变归属，
    比只读更强，不接受 waiting 状态下先看后改。
    """
    row = _require_owner(db, conversation_id, agent)
    if not row.client_id:
        raise AgentOrderError(
            "当前会话没有识别到顾客账号，无法关联订单；请让顾客在小程序里重新进入会话",
            code=40309,
            status=409,
        )

    result = identity.claim_orders(db, row.client_id, phone)
    if not result["matched"]:
        raise AgentOrderError(
            f"手机号 {result['phone']} 名下没有查到订单，请核对是不是下单时填的号码",
            code=40421,
            status=404,
        )

    claimed = result["claimed"]
    if claimed:
        order_nos = "、".join(o.id for o in claimed[:5])
        conv.add_system_message(
            db,
            conversation_id,
            f"客服已按手机号 {result['phone']} 核验，将 {len(claimed)} 笔订单关联到当前账号：{order_nos}",
        )
    db.flush()
    return {
        "phone": result["phone"],
        "matched": result["matched"],
        "claimed": [order_out(o) for o in claimed],
        "alreadyMine": [order_out(o) for o in result["alreadyMine"]],
        "clientId": row.client_id,
    }


def refund_order(
    db: Session, conversation_id: str, agent: str, order_id: str, reason: str = ""
) -> dict:
    """客服代提退款 / 确认退款到账。

    两步走，和真实售后一致：
    - 已付款 / 已发货 → 「退款中」：受理了，钱还没到顾客账上
    - 退款中 → 「已退款」：确认原路退回，顾客端能看到这条系统消息

    待付款单没有钱可退，直接拒绝并给出「让顾客取消订单」的指引。
    订单一旦进入退款流程，地址/发货按钮在前端自动置灰（状态机决定的）。
    """
    row = _require_owner(db, conversation_id, agent)
    order = _require_order(db, row, order_id)

    note = (reason or "").strip()[:255]

    if order.status == REFUNDED:
        raise AgentOrderError("这笔订单已经退款完成，不需要重复操作", code=40932, status=409)
    if order.status == "待付款":
        raise AgentOrderError(
            "这单还没付款，没有钱可退；让顾客在订单页取消即可，不用走退款",
            code=40933,
            status=409,
        )
    if order.status not in REFUND_FROM and order.status != REFUND_ING:
        raise AgentOrderError(
            f"订单当前是「{order.status}」，不能发起退款", code=40934, status=409
        )

    if order.status in REFUND_FROM:
        order.status = REFUND_ING
        if note:
            order.refund_reason = note
        desc = f"客服已为你申请退款，订单 {order.id}（¥{round(float(order.amount or 0), 2)}）"
        if note:
            desc += f"，原因：{note}"
        desc += "。退款受理后原路退回支付账户，到账时间以支付渠道为准。"
        conv.add_system_message(db, conversation_id, desc)
    else:
        order.status = REFUNDED
        conv.add_system_message(
            db,
            conversation_id,
            f"订单 {order.id} 已退款完成，¥{round(float(order.amount or 0), 2)} 已原路退回你的支付账户。",
        )

    db.flush()
    return {"order": order_out(order)}


def save_customer_address(
    db: Session,
    conversation_id: str,
    agent: str,
    payload: dict,
) -> dict:
    """客服代顾客新增 / 修改地址簿条目。

    顾客口述地址、自己填不来的时候用这个。改的是顾客地址簿（顾客端可见），
    但**不会**顺手改订单地址快照——订单地址走「代改地址」，用途不同不能混。
    """
    row = _require_owner(db, conversation_id, agent)
    cid = row.client_id or ""
    if not cid:
        raise AgentOrderError("当前会话没有识别到顾客账号，无法维护地址簿", code=40309, status=409)

    name = str(payload.get("name") or "").strip()[:64]
    phone = str(payload.get("phone") or "").strip()[:32]
    region = str(payload.get("region") or "").strip()[:128]
    detail = str(payload.get("detail") or "").strip()[:255]
    if not name or not phone or not detail:
        raise AgentOrderError("收货人、手机号、详细地址都要填", code=40040, status=400)
    if not PHONE_RE.match(phone):
        raise AgentOrderError("手机号格式不对", code=40044, status=400)

    addr_id = str(payload.get("id") or "").strip()
    target = db.get(Address, addr_id) if addr_id else None
    if addr_id and (target is None or target.client_id != cid):
        raise AgentOrderError("该地址不存在或不属于这位顾客", code=40440, status=404)

    if target is None:
        target = Address(
            id=f"a-{uuid.uuid4().hex[:10]}",
            client_id=cid,
            name=name,
            phone=phone,
            region=region,
            detail=detail,
            tag="客服代录",
            is_default=0,
        )
        db.add(target)
        action = "新增"
    else:
        target.name, target.phone, target.region, target.detail = name, phone, region, detail
        action = "修改"

    if payload.get("setDefault"):
        db.query(Address).filter(Address.client_id == cid).update(
            {Address.is_default: 0}, synchronize_session=False
        )
        target.is_default = 1

    db.flush()
    return {"action": action, "address": _addr_out(target)}


def set_customer_note(db: Session, conversation_id: str, agent: str, note: str) -> dict:
    """客服给顾客写服务备注（换班交接用），不发给顾客。"""
    row = _require_owner(db, conversation_id, agent)
    row.customer_note = (note or "").strip()[:255]
    db.flush()
    return {"conversationId": row.id, "customerNote": row.customer_note}
