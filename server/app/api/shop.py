"""小程序端接口：收货地址 / 购物车 / 收藏 / 评价。

用户标识用 `clientId`（小程序本地生成的设备级标识），因为没有接微信登录。
**不伪造登录态**：没有 clientId 的请求一律 400，让前端必须先有标识。
接上 wx.login 后把 clientId 换成 openid 即可，接口形状不用动。
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import get_db
from app.models import Address, CartItem, Favorite, Order, Product, Review
from app.schemas import (
    AddressIn,
    CartAddIn,
    CartUpdateIn,
    ReviewCreateIn,
)

router = APIRouter(prefix="/shop", tags=["小程序"])


def _need_client(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid:
        raise ApiError("缺少 clientId：小程序端必须先有用户标识", 40040, 400)
    return cid[:64]


def _money(v: float) -> float:
    return round(float(v or 0), 2)


# ---------------- 收货地址 ----------------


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


@router.get("/addresses")
def list_addresses(
    request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    rows = (
        db.query(Address)
        .filter(Address.client_id == cid)
        .order_by(Address.is_default.desc(), Address.created_at.desc())
        .all()
    )
    return ok([_addr_out(r) for r in rows], request)


@router.post("/addresses")
def create_address(
    payload: AddressIn, request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    if not payload.name.strip() or not payload.phone.strip() or not payload.detail.strip():
        raise ApiError("收货人、手机号、详细地址都不能为空", 40041, 400)

    # 第一条地址自动设为默认，省得用户第一次下单时找不到地址
    count = db.query(func.count(Address.id)).filter(Address.client_id == cid).scalar() or 0
    is_default = 1 if (payload.isDefault or count == 0) else 0
    if is_default:
        db.query(Address).filter(Address.client_id == cid).update({"is_default": 0})

    addr = Address(
        id=f"ad-{uuid.uuid4().hex[:10]}",
        client_id=cid,
        name=payload.name.strip()[:64],
        phone=payload.phone.strip()[:32],
        region=payload.region.strip()[:128],
        detail=payload.detail.strip()[:255],
        tag=payload.tag.strip()[:16],
        is_default=is_default,
    )
    db.add(addr)
    db.commit()
    db.refresh(addr)
    return ok(_addr_out(addr), request)


@router.put("/addresses/{address_id}")
def update_address(
    address_id: str,
    payload: AddressIn,
    request: Request,
    clientId: str = Query(""),
    db: Session = Depends(get_db),
):
    cid = _need_client(clientId)
    addr = db.get(Address, address_id)
    if not addr or addr.client_id != cid:
        raise ApiError("地址不存在", 40440, 404)

    if payload.isDefault:
        db.query(Address).filter(Address.client_id == cid).update({"is_default": 0})
        addr.is_default = 1
    addr.name = payload.name.strip()[:64]
    addr.phone = payload.phone.strip()[:32]
    addr.region = payload.region.strip()[:128]
    addr.detail = payload.detail.strip()[:255]
    addr.tag = payload.tag.strip()[:16]
    db.commit()
    db.refresh(addr)
    return ok(_addr_out(addr), request)


@router.delete("/addresses/{address_id}")
def delete_address(
    address_id: str, request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    addr = db.get(Address, address_id)
    if not addr or addr.client_id != cid:
        raise ApiError("地址不存在", 40440, 404)
    was_default = bool(addr.is_default)
    db.delete(addr)
    db.commit()
    # 删掉的是默认地址时，把剩下的第一条顶上去，否则下次下单又没有默认地址
    if was_default:
        nxt = (
            db.query(Address)
            .filter(Address.client_id == cid)
            .order_by(Address.created_at.desc())
            .first()
        )
        if nxt:
            nxt.is_default = 1
            db.commit()
    return ok({"deleted": address_id}, request)


# ---------------- 购物车 ----------------


def _cart_out(db: Session, cid: str) -> dict:
    rows = (
        db.query(CartItem)
        .filter(CartItem.client_id == cid)
        .order_by(CartItem.created_at.desc())
        .all()
    )
    items = []
    checked_amount = 0.0
    checked_qty = 0
    for row in rows:
        product = db.get(Product, row.product_id)
        if not product:
            # 商品已被删除：购物车里不能留幽灵条目
            db.delete(row)
            continue
        price = _money(product.price)
        line = _money(price * row.qty)
        if row.checked:
            checked_amount = _money(checked_amount + line)
            checked_qty += row.qty
        items.append(
            {
                "id": row.id,
                "productId": product.id,
                "title": product.title,
                "image": product.image,
                "price": price,
                "qty": row.qty,
                "checked": bool(row.checked),
                "stock": product.stock,
                "status": product.status,
                "lineAmount": line,
                # 库存不足或已下架时前端要置灰，不允许勾选结算
                "available": product.status == "在售" and product.stock >= row.qty,
            }
        )
    db.commit()
    return {
        "items": items,
        "checkedQty": checked_qty,
        "checkedAmount": checked_amount,
        "total": len(items),
    }


@router.get("/cart")
def get_cart(request: Request, clientId: str = Query(""), db: Session = Depends(get_db)):
    return ok(_cart_out(db, _need_client(clientId)), request)


@router.post("/cart")
def add_to_cart(
    payload: CartAddIn, request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    product = db.get(Product, payload.productId)
    if not product:
        raise ApiError("商品不存在", 40401, 404)

    qty = max(int(payload.qty or 1), 1)
    row = (
        db.query(CartItem)
        .filter(CartItem.client_id == cid, CartItem.product_id == product.id)
        .first()
    )
    new_qty = (row.qty if row else 0) + qty
    if product.stock and new_qty > product.stock:
        raise ApiError(f"库存不足：仅剩 {product.stock} 件", 40921, 409)

    if row:
        row.qty = new_qty
        row.checked = 1
    else:
        row = CartItem(
            id=f"ci-{uuid.uuid4().hex[:10]}",
            client_id=cid,
            product_id=product.id,
            qty=new_qty,
            checked=1,
        )
        db.add(row)
    db.commit()
    return ok(_cart_out(db, cid), request)


@router.patch("/cart/{item_id}")
def update_cart_item(
    item_id: str,
    payload: CartUpdateIn,
    request: Request,
    clientId: str = Query(""),
    db: Session = Depends(get_db),
):
    cid = _need_client(clientId)
    row = db.get(CartItem, item_id)
    if not row or row.client_id != cid:
        raise ApiError("购物车条目不存在", 40441, 404)

    if payload.qty is not None:
        qty = max(int(payload.qty), 1)
        product = db.get(Product, row.product_id)
        if product and product.stock and qty > product.stock:
            raise ApiError(f"库存不足：仅剩 {product.stock} 件", 40921, 409)
        row.qty = qty
    if payload.checked is not None:
        row.checked = 1 if payload.checked else 0
    db.commit()
    return ok(_cart_out(db, cid), request)


@router.delete("/cart/{item_id}")
def remove_cart_item(
    item_id: str, request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    row = db.get(CartItem, item_id)
    if not row or row.client_id != cid:
        raise ApiError("购物车条目不存在", 40441, 404)
    db.delete(row)
    db.commit()
    return ok(_cart_out(db, cid), request)


# ---------------- 收藏 ----------------


@router.get("/favorites")
def list_favorites(
    request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    cid = _need_client(clientId)
    rows = (
        db.query(Favorite)
        .filter(Favorite.client_id == cid)
        .order_by(Favorite.created_at.desc())
        .all()
    )
    items = []
    for row in rows:
        product = db.get(Product, row.product_id)
        if not product:
            db.delete(row)
            continue
        items.append(
            {
                "id": row.id,
                "productId": product.id,
                "title": product.title,
                "image": product.image,
                "price": _money(product.price),
                "stock": product.stock,
                "status": product.status,
            }
        )
    db.commit()
    return ok(items, request)


@router.post("/favorites/{product_id}")
def toggle_favorite(
    product_id: str, request: Request, clientId: str = Query(""), db: Session = Depends(get_db)
):
    """收藏 / 取消收藏（同一个接口翻转状态，前端不用记两份逻辑）。"""
    cid = _need_client(clientId)
    if not db.get(Product, product_id):
        raise ApiError("商品不存在", 40401, 404)

    row = (
        db.query(Favorite)
        .filter(Favorite.client_id == cid, Favorite.product_id == product_id)
        .first()
    )
    if row:
        db.delete(row)
        db.commit()
        return ok({"favorited": False, "productId": product_id}, request)

    db.add(
        Favorite(id=f"fv-{uuid.uuid4().hex[:10]}", client_id=cid, product_id=product_id)
    )
    db.commit()
    return ok({"favorited": True, "productId": product_id}, request)


# ---------------- 评价 ----------------


@router.get("/reviews/{product_id}")
def list_reviews(product_id: str, request: Request, db: Session = Depends(get_db)):
    rows = (
        db.query(Review)
        .filter(Review.product_id == product_id)
        .order_by(Review.created_at.desc())
        .limit(50)
        .all()
    )
    total = len(rows)
    avg = round(sum(r.rating for r in rows) / total, 1) if total else 0
    return ok(
        {
            "items": [
                {
                    "id": r.id,
                    "nickname": r.nickname or "匿名买家",
                    "rating": r.rating,
                    "content": r.content,
                    "createdAt": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
                }
                for r in rows
            ],
            "total": total,
            "average": avg,
        },
        request,
    )


@router.post("/reviews")
def create_review(
    payload: ReviewCreateIn,
    request: Request,
    clientId: str = Query(""),
    db: Session = Depends(get_db),
):
    """评价必须绑定一笔真实订单，且该订单必须是本人下的、已完成的。

    没下过单不能评价——否则评价区会变成可以随便刷的地方。
    """
    cid = _need_client(clientId)
    order = db.get(Order, payload.orderId)
    if not order or order.client_id != cid:
        raise ApiError("订单不存在或不属于你", 40442, 404)
    if order.status != "已完成":
        raise ApiError(f"订单当前是「{order.status}」，完成后才能评价", 40922, 409)

    exists = (
        db.query(Review)
        .filter(Review.order_id == order.id, Review.client_id == cid)
        .first()
    )
    if exists:
        raise ApiError("这笔订单已经评价过了", 40923, 409)

    content = payload.content.strip()
    if not content:
        raise ApiError("评价内容不能为空", 40042, 400)

    review = Review(
        id=f"rv-{uuid.uuid4().hex[:10]}",
        product_id=order.product_id,
        client_id=cid,
        nickname=(payload.nickname or order.customer or "匿名买家")[:64],
        rating=max(1, min(int(payload.rating or 5), 5)),
        content=content[:500],
        order_id=order.id,
    )
    db.add(review)
    db.commit()
    return ok({"id": review.id, "productId": review.product_id}, request)
