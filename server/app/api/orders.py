"""订单与售后：状态机校验，禁止非法跃迁，不伪造退款成功。"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, tuple_
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok, page
from app.db import get_db
from app.models import Address, CartItem, Order, Product
from app.schemas import OrderAddressIn, OrderClaimIn, OrderStatusIn, OrderSubmitIn
from app.services import conversation as conv_module
from app.services import identity
from app.services.conversation import ADDRESS_EDITABLE

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/orders", tags=["订单"])

# 手机号：只挡明显不是号码的输入，不做运营商级校验
PHONE_RE = re.compile(r"^[0-9+\-\s]{6,20}$")

# 合法状态跃迁（对齐 PRD M8）
TRANSITIONS: dict[str, set[str]] = {
    "待付款": {"已付款", "退款中"},
    "已付款": {"已发货", "退款中"},
    "已发货": {"已完成", "退款中"},
    "已完成": {"退款中"},
    "退款中": {"已退款", "已发货"},
    "已退款": set(),
}


def _out(o: Order, image: str = "") -> dict:
    items = json.loads(o.items or "[]") if o.items else []
    if not isinstance(items, list):
        items = []
    return {
        "id": o.id,
        "customer": o.customer,
        "product": o.product,
        "productId": o.product_id,
        "qty": o.qty,
        "amount": o.amount,
        "status": o.status,
        "logistics": o.logistics,
        "channel": o.channel,
        "clientId": o.client_id,
        "address": json.loads(o.address or "{}") if o.address else {},
        "remark": o.remark,
        "items": items,
        # 列表/详情都要有商品图：前端只认一个字段，不自己去翻 items
        "image": image or next(
            (it.get("image") for it in items if isinstance(it, dict) and it.get("image")), ""
        ),
        "createdAt": o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "",
    }


def _product_images(db: Session, orders: list[Order]) -> dict[str, str]:
    """老订单没有 items（早期下单没写明细），用商品主图兜底，避免列表出现一片空白。"""
    missing = [
        o.product_id
        for o in orders
        if o.product_id
        and not any(
            isinstance(it, dict) and it.get("image")
            for it in (json.loads(o.items or "[]") if o.items else [])
        )
    ]
    if not missing:
        return {}
    rows = db.query(Product.id, Product.image).filter(Product.id.in_(set(missing))).all()
    return {pid: (img or "") for pid, img in rows}


@router.get("")
def list_orders(
    request: Request,
    status: str | None = None,
    customer: str | None = None,
    channel: str | None = None,
    clientId: str = Query(""),
    client_id: str = Query(""),
    page_no: int = Query(1, alias="page", ge=1),
    size: int = Query(20, ge=1, le=200),
    cursor: str | None = None,
    db: Session = Depends(get_db),
):
    """订单列表（同时兼容传统页码分页与 O(log N) Keyset 游标深分页）。"""
    cid = (clientId or client_id or "").strip()
    q = db.query(Order)
    if status:
        q = q.filter(Order.status == status)
    if customer:
        q = q.filter(Order.customer == customer)
    if channel:
        q = q.filter(Order.channel == channel)
    if cid:
        q = q.filter(Order.client_id == cid[:64])

    if isinstance(cursor, str):
        cq = q
        if cursor.strip():
            try:
                ts_str, cur_id = cursor.strip().split("|", 1)
                cur_ts = datetime.fromisoformat(ts_str)
            except ValueError as exc:
                raise ApiError("无效的游标参数 cursor", 40045, 400) from exc
            # SQL 行值元组比较，直接命中 (created_at, id) 联合索引，避免 OR 导致索引退化
            cq = cq.filter(tuple_(Order.created_at, Order.id) < (cur_ts, cur_id))
        rows = cq.order_by(Order.created_at.desc(), Order.id.desc()).limit(size + 1).all()
        has_more = len(rows) > size
        page_rows = rows[:size]
        imgs = _product_images(db, page_rows)
        next_cursor = (
            f"{page_rows[-1].created_at.isoformat()}|{page_rows[-1].id}"
            if (has_more and page_rows and page_rows[-1].created_at)
            else None
        )
        return ok(
            {
                "items": [_out(o, imgs.get(o.product_id, "")) for o in page_rows],
                "pagination": {
                    "mode": "keyset_cursor",
                    "size": size,
                    "hasMore": has_more,
                    "nextCursor": next_cursor,
                },
            },
            request,
        )

    total = q.count()
    rows = q.order_by(Order.created_at.desc(), Order.id.desc()).offset((page_no - 1) * size).limit(size).all()
    imgs = _product_images(db, rows)
    return ok(page([_out(o, imgs.get(o.product_id, "")) for o in rows], total, page_no, size), request)


@router.post("/claim")
def claim_orders(payload: OrderClaimIn, request: Request, db: Session = Depends(get_db)):
    """顾客用下单手机号找回「落在旧账号下」的订单。

    小程序的用户标识是设备级 clientId，换手机/清缓存就会变，订单跟着旧账号走。
    顾客报下单手机号，核验一致后把订单关联到当前账号——这是真实电商的标准核身路径，
    比「凭订单号直接给看」安全：订单号可以被人转发，手机号是本人的。
    """
    cid = (payload.clientId or "").strip()
    if not cid:
        raise ApiError("缺少 clientId：小程序端必须先有用户标识", 40040, 400)
    phone = (payload.phone or "").strip()
    if not identity.MOBILE_RE.fullmatch(phone):
        raise ApiError("请输入 11 位下单手机号", 40044, 400)

    result = identity.claim_orders(db, cid, phone)
    if not result["matched"]:
        raise ApiError(
            f"手机号 {result['phone']} 名下没有查到订单，请确认是下单时填的号码", 40421, 404
        )
    db.commit()

    hits = result["claimed"] or result["alreadyMine"]
    hits.sort(key=lambda o: o.created_at or datetime.min, reverse=True)
    imgs = _product_images(db, hits)
    return ok(
        {
            "phone": result["phone"],
            "claimed": len(result["claimed"]),
            "total": result["matched"],
            "orders": [_out(o, imgs.get(o.product_id, "")) for o in hits],
        },
        request,
    )


@router.get("/{order_id}")
def get_order(
    order_id: str,
    request: Request,
    clientId: str = Query(""),
    client_id: str = Query(""),
    db: Session = Depends(get_db),
):
    """订单详情。带 clientId 时校验归属，别人的订单连存在性都不透露。"""
    o = db.get(Order, order_id)
    if not o:
        raise ApiError("订单不存在", 40420, 404)
    cid = (clientId or client_id or "").strip()
    if cid and (not o.client_id or o.client_id != cid[:64]):
        # 与改地址接口同一口径：先归属后其它，避免用单号试探别人订单
        raise ApiError("订单不属于当前用户", 40307, 403)
    return ok(_out(o, _product_images(db, [o]).get(o.product_id, "")), request)


@router.post("")
def create_order(request: Request, db: Session = Depends(get_db)):
    o = Order(
        id=f"o-{uuid.uuid4().hex[:10]}",
        customer="新客户",
        product="",
        amount=0,
        status="待付款",
        logistics="",
    )
    db.add(o)
    db.commit()
    return ok(_out(o), request)


@router.post("/submit")
def submit_order(payload: OrderSubmitIn, request: Request, db: Session = Depends(get_db)):
    """真实下单：小程序 / H5 下单端调用。

    校验商品在售 + 库存充足，扣减库存并落库；状态停在「待付款」——
    未接入微信支付，因此不伪造「已付款」。

    `items` 有值时按购物车多商品结算（同一笔订单），为空则按单商品下单。
    """
    # 归一化成统一的明细列表
    lines: list[tuple[str, int]] = []
    if payload.items:
        for it in payload.items:
            pid = str(it.get("productId") or "").strip()
            if not pid:
                continue
            try:
                qty = max(int(it.get("qty") or 1), 1)
            except (TypeError, ValueError):
                qty = 1
            lines.append((pid, qty))
    elif payload.productId:
        lines.append((payload.productId, max(int(payload.qty or 1), 1)))

    if not lines:
        raise ApiError("没有可下单的商品", 40043, 400)

    # 先整体校验，全部通过再扣库存：避免扣到一半失败留下脏数据
    resolved: list[tuple[Product, int]] = []
    for pid, qty in lines:
        product = db.get(Product, pid)
        if not product:
            raise ApiError("商品不存在", 40401, 404)
        if product.status != "在售":
            raise ApiError(f"「{product.title[:20]}」当前{product.status}，无法下单", 40920, 409)
        if product.stock < qty:
            raise ApiError(
                f"「{product.title[:20]}」库存不足：仅剩 {product.stock} 件", 40921, 409
            )
        resolved.append((product, qty))

    address_snapshot: dict = {}
    if payload.addressId:
        addr = db.get(Address, payload.addressId)
        if not addr or (payload.clientId and addr.client_id != payload.clientId):
            raise ApiError("收货地址不存在", 40440, 404)
        address_snapshot = {
            "name": addr.name,
            "phone": addr.phone,
            "region": addr.region,
            "detail": addr.detail,
        }

    total_amount = 0.0
    items_out = []
    for product, qty in resolved:
        product.stock -= qty
        product.sales += qty
        line = round(product.price * qty, 2)
        total_amount = round(total_amount + line, 2)
        items_out.append(
            {
                "productId": product.id,
                "title": product.title,
                "image": product.image,
                "price": product.price,
                "qty": qty,
                "lineAmount": line,
            }
        )

    first_product, first_qty = resolved[0]
    order = Order(
        id=f"o-{uuid.uuid4().hex[:10]}",
        customer=(payload.customer or address_snapshot.get("name") or "匿名客户")[:60],
        product=first_product.title if len(resolved) == 1 else f"{first_product.title} 等{len(resolved)}件",
        product_id=first_product.id,
        qty=sum(q for _, q in resolved),
        amount=total_amount,
        status="待付款",
        logistics="",
        channel=(payload.channel or "小程序")[:16],
        client_id=(payload.clientId or "")[:64],
        address=json.dumps(address_snapshot, ensure_ascii=False) if address_snapshot else "",
        remark=(payload.remark or "")[:255],
        items=json.dumps(items_out, ensure_ascii=False),
    )
    db.add(order)

    # 购物车结算：把已下单的条目清掉
    if payload.items and payload.clientId:
        ids = [pid for pid, _ in lines]
        db.query(CartItem).filter(
            CartItem.client_id == payload.clientId, CartItem.product_id.in_(ids)
        ).delete(synchronize_session=False)

    db.commit()
    db.refresh(order)
    return ok(_out(order), request)


@router.patch("/{order_id}/address")
def update_order_address(
    order_id: str,
    payload: OrderAddressIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """顾客自助改地址：本人 + 未发货才可改。

    校验顺序刻意固定为「存在 → 归属 → 状态 → 格式」：
    - 归属先于状态，避免拿别人的单号试探出「这单发没发货」；
    - 归属不符时统一回「订单不属于当前用户」，不区分「不存在」与「不是你的」。
    成功后回写订单地址快照，可选写入地址簿，并在会话里留一条 system 消息供双方追溯。
    """
    o = db.get(Order, order_id)
    if not o:
        raise ApiError("订单不存在", 40420, 404)

    cid = (payload.clientId or "").strip()
    if not cid:
        raise ApiError("缺少 clientId：小程序端必须先有用户标识", 40040, 400)
    if not o.client_id or o.client_id != cid[:64]:
        raise ApiError("订单不属于当前用户，无法修改", 40307, 403)

    if o.status not in ADDRESS_EDITABLE:
        raise ApiError(
            f"订单当前是「{o.status}」，地址无法修改，请联系客服", 40930, 409
        )

    name = (payload.name or "").strip()
    phone = (payload.phone or "").strip()
    region = (payload.region or "").strip()
    detail = (payload.detail or "").strip()
    if not name or not phone or not detail:
        raise ApiError("收货人、手机号、详细地址都不能为空", 40041, 400)
    if not PHONE_RE.match(phone):
        raise ApiError("手机号格式不正确", 40044, 400)

    snapshot = {
        "name": name[:64],
        "phone": phone[:32],
        "region": region[:128],
        "detail": detail[:255],
    }
    o.address = json.dumps(snapshot, ensure_ascii=False)
    if not o.customer:
        o.customer = snapshot["name"]

    synced = False
    if payload.syncToBook:
        exists = (
            db.query(Address)
            .filter(
                Address.client_id == cid,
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
                    client_id=cid,
                    name=snapshot["name"],
                    phone=snapshot["phone"],
                    region=snapshot["region"],
                    detail=snapshot["detail"],
                    tag="自助修改",
                    is_default=0,
                )
            )
            synced = True

    db.commit()
    db.refresh(o)

    conv_id = (payload.conversationId or "").strip()
    if conv_id:
        # 会话通知单独提交：即使这一步失败，地址也已经改好了，不该把成功当失败返回
        try:
            full = " ".join(x for x in (snapshot["region"], snapshot["detail"]) if x)
            conv_module.add_system_message(
                db, conv_id, f"顾客已修改订单 {o.id} 的收货地址：{snapshot['name']} {snapshot['phone']} {full}"
            )
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            logger.warning("order address: 会话通知写入失败 %s", exc)

    return ok(
        {
            "id": o.id,
            "status": o.status,
            "address": snapshot,
            "syncedToBook": synced,
            "canEditAddress": o.status in ADDRESS_EDITABLE,
            "message": "地址已更新",
        },
        request,
    )


@router.patch("/{order_id}/status")
def change_status(
    order_id: str, payload: OrderStatusIn, request: Request, db: Session = Depends(get_db)
):
    o = db.get(Order, order_id)
    if not o:
        raise ApiError("订单不存在", 40420, 404)
    target = payload.status
    allowed = TRANSITIONS.get(o.status, set())
    if target not in allowed:
        raise ApiError(
            f"非法状态跃迁：{o.status} → {target}（允许：{'、'.join(sorted(allowed)) or '无'}）",
            40901,
            409,
        )
    o.status = target
    if target == "已发货" and not o.logistics:
        o.logistics = f"顺丰速运 SF{datetime.now().strftime('%m%d%H%M%S')}"
    db.commit()
    return ok(_out(o), request)


@router.get("/summary")
def summary(request: Request, db: Session = Depends(get_db)):
    rows = db.query(Order.status, func.count(Order.id)).group_by(Order.status).all()
    counts = {r[0]: r[1] for r in rows}
    amount = db.query(func.coalesce(func.sum(Order.amount), 0)).filter(
        Order.status.in_(["已付款", "已发货", "已完成"])
    ).scalar() or 0
    return ok({"counts": counts, "revenue": float(amount), "total": sum(counts.values())}, request)
