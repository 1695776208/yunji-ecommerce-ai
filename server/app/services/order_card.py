"""会话订单卡：AI 帮顾客找到「是哪一单」，并把这一单渲染成一张卡片。

四条纪律：
1. **只认本人订单**：顾客端的订单只按 `clientId` 归属查，绝不接受前端传任意订单号
   去读别人的单；订单号在库里但 client_id 对不上，一律当作「查不到」，连是否存在都不透露。
2. **默认取最近一单**：顾客没说订单号时用最近下单的那笔，并在话里说明「按最近一单」，
   不说成唯一一单；有多笔时给出可点的候选，让顾客一句话就能改指。
3. **事实只来自库表**：金额、状态、物流单号、收货地址全部照抄 orders 表，
   大模型只负责把这些数字说成人话。
4. **人工模式下 AI 不抢答**：卡片照常附上（坐席也要看同一份事实），但不再生成 AI 文案。

卡片以 `meta` 存成 `{"kind":"order_card", "order":{...}}`，前端解析后渲染，坏 JSON 直接忽略。
"""
from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from app.models import ChatMessage, Order
from app.services.conversation import ADDRESS_EDITABLE

# 订单号：本系统是 o-xxxxxxxxxx，另外容忍纯数字长号（1688/拼多多那类外部单号）
ORDER_ID_RE = re.compile(r"\b([oO]-[0-9a-zA-Z]{6,20})\b")
RAW_NO_RE = re.compile(r"(?<![0-9A-Za-z])([0-9]{8,24})(?![0-9A-Za-z])")

CARD_KIND = "order_card"
ADDRESS_CARD_KIND = "address_card"

# 顾客这些说法时，说明他是想按「最近一单」来问
LATEST_HINTS = ("最近", "上一单", "刚才", "最后一单", "最新")

# 改地址意图：命中这些说法就把「地址修改卡」推给顾客，让他自己填
ADDRESS_HINTS = (
    "改地址", "换地址", "地址改", "地址错", "地址填错", "填错地址", "换个地址",
    "收货地址", "收货人", "收件人", "改电话", "电话改", "手机号改", "改名字",
    "地址不对", "寄错地方", "换个收件", "号码填错", "电话填错", "手机号填错",
)

# 取消订单意图：待付款可自助取消；已发货/已付款要走售后或人工
CANCEL_HINTS = (
    "取消订单", "订单取消", "我要取消", "想取消", "不想要了", "不要了",
    "撤单", "取消这单", "取消购买", "拍了不要", "拍错了",
)


def wants_cancel(text: str) -> bool:
    q = text or ""
    return any(w in q for w in CANCEL_HINTS)

# 「改一下 o-xxx 的地址」「把收货地址换成…」这类把动词和名词拆开写的说法：
# 上表是连写的整词，这里再补一组「改/换 + 若干字符 + 地址/收件人」的组合判断。
# 窗口取 30 字符：顾客常把一整串订单号夹在动词和「地址」之间，窗口太短会漏。
_ADDR_VERB = ("改", "换", "填写", "重填", "修改", "更新")
_ADDR_NOUN = ("地址", "收件人", "收货人", "手机号", "电话", "号码")
_ADDR_WINDOW = 30


def wants_address_change(text: str) -> bool:
    q = text or ""
    if any(w in q for w in ADDRESS_HINTS):
        return True
    for v in _ADDR_VERB:
        idx = q.find(v)
        while idx >= 0:
            tail = q[idx + len(v) : idx + len(v) + _ADDR_WINDOW]
            if any(n in tail for n in _ADDR_NOUN):
                return True
            idx = q.find(v, idx + 1)
    return False


# 取消订单可自助处理的状态：还没付钱的直接关掉
CANCELABLE = {"待付款"}


def order_card(o: Order) -> dict:
    """订单卡片。字段与坐席端 order_out 对齐，前端只写一套渲染。"""
    try:
        address = json.loads(o.address or "{}")
    except (TypeError, json.JSONDecodeError):
        address = {}
    try:
        items = json.loads(o.items or "[]")
    except (TypeError, json.JSONDecodeError):
        items = []
    if not isinstance(address, dict):
        address = {}
    if not isinstance(items, list):
        items = []
    return {
        "id": o.id,
        "product": o.product or "",
        "productId": o.product_id or "",
        "qty": int(o.qty or 0),
        "amount": round(float(o.amount or 0), 2),
        "status": o.status or "",
        "logistics": o.logistics or "",
        "customer": o.customer or "",
        "address": {
            "name": address.get("name", ""),
            "phone": address.get("phone", ""),
            "region": address.get("region", ""),
            "detail": address.get("detail", ""),
        },
        "items": items,
        # 卡片头图：前端只认 image 一个字段，避免每处都去翻 items[0]
        "image": next(
            (it.get("image") for it in items if isinstance(it, dict) and it.get("image")), ""
        ),
        "createdAt": o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "",
    }


def extract_order_no(text: str) -> str:
    """从顾客消息里抠订单号，抠不到返回空串。"""
    s = text or ""
    m = ORDER_ID_RE.search(s)
    if m:
        return m.group(1)
    m = RAW_NO_RE.search(s)
    return m.group(1) if m else ""


def my_orders(db: Session, client_id: str, limit: int = 10) -> list[Order]:
    """本人订单，按最近下单倒序。没有 clientId 时返回空列表，不按手机号之类的弱标识猜。"""
    cid = (client_id or "").strip()
    if not cid:
        return []
    return (
        db.query(Order)
        .filter(Order.client_id == cid)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(min(max(limit, 1), 50))
        .all()
    )


def resolve(
    db: Session, client_id: str, text: str, payload_order_id: str = ""
) -> tuple[Order | None, str, list[Order]]:
    """确定顾客问的是哪一笔。

    返回 (命中订单, 匹配方式, 本人最近订单列表)。
    匹配方式：explicit（顾客给了单号）/ latest（按最近一单）/ none（查不到或没有订单）。
    """
    orders = my_orders(db, client_id)
    allowed = {o.id for o in orders}

    # 1) 顾客自己说了单号：只认归属，别人的单号一律视为不存在
    wanted = (payload_order_id or "").strip() or extract_order_no(text)
    if wanted:
        if wanted in allowed:
            return next(o for o in orders if o.id == wanted), "explicit", orders
        hit = db.get(Order, wanted)
        if hit is not None and hit.client_id and hit.client_id == client_id:
            return hit, "explicit", orders
        return None, "none", orders

    # 2) 没给单号：取最近一单
    if orders:
        return orders[0], "latest", orders
    return None, "none", orders


def order_facts(o: Order, matched_by: str, total: int) -> str:
    """给大模型的事实块。数字全部来自库表，明确告诉模型这单是怎么定位的。"""
    addr = order_card(o)["address"]
    lines = [
        f"订单号：{o.id}",
        f"商品：{o.product} × {o.qty}",
        f"金额：{float(o.amount or 0):g} 元",
        f"订单状态：{o.status}",
        f"下单时间：{o.created_at.strftime('%Y-%m-%d %H:%M') if o.created_at else '未知'}",
        f"物流单号：{o.logistics or '尚未生成'}",
        f"收货信息：{addr['name']} {addr['phone']} {addr['region']} {addr['detail']}".strip(),
        f"定位方式：{'顾客提供的订单号' if matched_by == 'explicit' else '顾客未给单号，按最近一单'}",
        f"该顾客在店内的订单共 {total} 笔",
    ]
    return "\n".join(lines)


def pick_address_target(
    orders: list[Order], matched: Order | None, given_no: str = ""
) -> tuple[Order | None, str]:
    """顾客说要改地址时，决定到底推哪一单的地址卡。

    规则（顺序固定）：
    1. 顾客点名单号 → 就用那一单，锁定就如实说锁定，不偷换；
    2. 没点名、最近一单可改 → 用它；
    3. 没点名、最近一单已发货但名下还有可改的单 → 自动切到最近一笔可改的，并说明换了哪一单。
       不这么做的话，顾客一句「我要改地址」只会收到一张锁定卡，等于把问题原样丢回去。

    返回 (目标订单, 换单说明)；说明为空表示无需解释。
    """
    if matched is None:
        return None, ""
    if given_no:
        return matched, ""
    if matched.status in ADDRESS_EDITABLE:
        return matched, ""
    editable = [o for o in orders if o.status in ADDRESS_EDITABLE]
    if not editable:
        return matched, ""
    note = (
        f"你最近一单 {matched.id} 已经是「{matched.status}」，地址改不了；"
        f"{editable[0].id} 还在「{editable[0].status}」，这张卡可以改。\n"
    )
    return editable[0], note


def with_card(msg: ChatMessage, card: dict, kind: str = CARD_KIND) -> ChatMessage:
    """把卡片挂到消息 meta 上，保留原有的意图/来源说明。"""
    original = msg.meta or ""
    msg.meta = json.dumps(
        {"kind": kind, "order": card, "note": original[:300]}, ensure_ascii=False
    )
    return msg


def address_card(o: Order) -> dict:
    """地址修改卡：给顾客在会话里自助改收货地址用。

    与订单卡共用订单快照字段，额外给出 canEdit（服务端口径）与锁定原因，
    前端只按 canEdit 渲染表单还是「地址已锁定」提示，不自己再判断状态。
    """
    card = order_card(o)
    editable = o.status in ADDRESS_EDITABLE
    card.update(
        {
            # 卡片自带 kind：接口直接返回时前端不必额外判断，和消息 meta 里的 kind 保持一致
            "kind": ADDRESS_CARD_KIND,
            "canEdit": editable,
            "lockReason": (
                ""
                if editable
                else f"订单已「{o.status}」，地址无法修改，如需帮助请联系客服"
            ),
        }
    )
    return card


def to_out(meta: str) -> dict:
    """把库里的 meta 转成给前端的结构：卡片直接摊平成 {id, product, ...}。

    不做这一层的话前端会变成 card.order.id / card.order.amount 双层取值，
    和坐席端 order_out 的扁平结构对不上，两边渲染要写两套代码。
    """
    parsed = parse_meta(meta)
    if not parsed:
        return {}
    return {"kind": parsed["kind"], **parsed["order"]}


def parse_meta(meta: str) -> dict:
    """解析消息 meta；不是卡片就返回空字典，前端据此决定普通气泡还是卡片。"""
    raw = (meta or "").strip()
    if not raw.startswith("{"):
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict) or data.get("kind") not in (CARD_KIND, ADDRESS_CARD_KIND):
        return {}
    if not isinstance(data.get("order"), dict):
        return {}
    return data
