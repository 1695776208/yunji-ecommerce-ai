"""支付：微信支付 v3（JSAPI / Native）+ 演示支付降级。

三条不可动摇的规则：
1. **只有微信回调能改「已付款」**（或 mock 模式下显式的演示接口），后台接口不许手工置位。
2. **回调幂等**：同一 transaction_id 重复推送不重复改单、不重复加销量。
3. **金额核对**：回调金额与订单金额不一致时，不改状态，只落一条异常记录等人工核对。
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.api.orders import TRANSITIONS
from app.config import settings
from app.db import get_db
from app.models import Order, PayRecord
from app.schemas import MockPayIn, PrepayIn, RefundIn
from app.services import wxpay

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/pay", tags=["支付"])

# 可通过退款回收的状态（未付款的单直接关掉即可，谈不上退款）
REFUNDABLE = ("已付款", "已发货", "已完成")
PAID_STATES = ("已付款", "已发货", "已完成")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _out(rec: PayRecord) -> dict:
    return {
        "id": rec.id,
        "orderId": rec.order_id,
        "outTradeNo": rec.out_trade_no,
        "transactionId": rec.transaction_id,
        "channel": rec.channel,
        "amount": wxpay.fen_to_yuan(rec.amount_fen),
        "amountFen": rec.amount_fen,
        "status": rec.status,
        "openid": (rec.openid[:6] + "***") if rec.openid else "",
        "note": rec.note,
        "paidAt": rec.paid_at,
        "createdAt": rec.created_at.strftime("%Y-%m-%d %H:%M") if rec.created_at else "",
    }


def _latest(db: Session, order_id: str) -> PayRecord | None:
    return (
        db.query(PayRecord)
        .filter(PayRecord.order_id == order_id)
        .order_by(PayRecord.created_at.desc())
        .first()
    )


@router.get("/config")
def pay_config(request: Request):
    """前端据此决定走真实支付还是演示支付，并展示缺什么。"""
    return ok(wxpay.status(), request)


@router.get("/status")
def pay_status(
    request: Request,
    order_id: str = Query(..., alias="orderId"),
    db: Session = Depends(get_db),
):
    order = db.get(Order, order_id)
    if not order:
        raise ApiError("订单不存在", 40420, 404)
    rec = _latest(db, order_id)
    ttl = settings.PAY_TTL_MINUTES
    left = 0
    if order.status == "待付款" and order.created_at:
        elapsed = (datetime.now() - order.created_at).total_seconds() / 60
        left = max(int(ttl - elapsed), 0)
    return ok(
        {
            "orderId": order.id,
            "orderStatus": order.status,
            "amount": order.amount,
            "payMode": settings.pay_mode,
            "record": _out(rec) if rec else None,
            "ttlMinutes": ttl,
            "expiresInMinutes": left,
        },
        request,
    )


@router.post("/prepay")
async def prepay(payload: PrepayIn, request: Request, db: Session = Depends(get_db)):
    """发起支付。

    - 真实模式：JSAPI 返回小程序 wx.requestPayment 参数，Native 返回 code_url；
    - 演示模式（未配商户号）：返回 mode=mock，**不会**把订单改成已付款，
      由前端明确提示「演示支付」，用户确认后调 /pay/mock-pay。
    """
    order = db.get(Order, payload.orderId)
    if not order:
        raise ApiError("订单不存在", 40420, 404)
    if order.status != "待付款":
        raise ApiError(f"订单当前是「{order.status}」，不能发起支付", 40920, 409)

    amount_fen = wxpay.yuan_to_fen(order.amount)
    if amount_fen <= 0:
        raise ApiError("订单金额为 0，无法发起支付", 40046, 400)

    if settings.pay_mode == "mock":
        rec = PayRecord(
            id=f"pay-{uuid.uuid4().hex[:12]}",
            order_id=order.id,
            out_trade_no=order.id,
            channel="mock",
            amount_fen=amount_fen,
            status="待支付",
            client_id=(payload.clientId or order.client_id)[:64],
            note="演示支付：未配置商户号，不产生真实扣款",
        )
        db.add(rec)
        db.commit()
        return ok(
            {
                "mode": "mock",
                "orderId": order.id,
                "recordId": rec.id,
                "amount": order.amount,
                "amountFen": amount_fen,
                "blockers": settings.pay_blockers,
                "tip": "当前未配置微信支付商户号，这是演示支付：点确认只改本地订单状态，不会扣款。",
            },
            request,
        )

    channel = payload.channel if payload.channel in ("jsapi", "native") else "jsapi"
    openid = ""
    if channel == "jsapi":
        if payload.code:
            try:
                session = await wxpay.code2session(payload.code)
                openid = session.get("openid", "")
            except Exception as exc:  # noqa: BLE001
                raise ApiError(f"微信登录失败：{str(exc)[:120]}", 40130, 400) from exc
        if not openid and payload.clientId:
            # 同一台设备上次授权过的 openid 可复用，免去每次重新 login
            prev = (
                db.query(PayRecord)
                .filter(PayRecord.client_id == payload.clientId, PayRecord.openid != "")
                .order_by(PayRecord.created_at.desc())
                .first()
            )
            openid = prev.openid if prev else ""
        if not openid:
            raise ApiError(
                "缺少 openid：小程序端请先调 wx.login 并把 code 一起提交", 40047, 400
            )

    rec = PayRecord(
        id=f"pay-{uuid.uuid4().hex[:12]}",
        order_id=order.id,
        out_trade_no=order.id,     # 一单一号：微信侧可重入，不会重复扣款
        channel=channel,
        amount_fen=amount_fen,
        status="待支付",
        openid=openid,
        client_id=(payload.clientId or order.client_id)[:64],
    )
    db.add(rec)
    db.flush()

    description = f"云库存优选-{(order.product or order.id)[:20]}"
    try:
        if channel == "jsapi":
            resp = await wxpay.jsapi_prepay(order.id, description, amount_fen, openid)
            prepay_id = resp.get("prepay_id", "")
            if not prepay_id:
                raise wxpay.WxPayError("微信未返回 prepay_id")
            rec.prepay_id = prepay_id
            rec.raw = json.dumps(resp, ensure_ascii=False)[:2000]
            params = wxpay.build_jsapi_pay_params(prepay_id, settings.WX_APPID)
            data = {"mode": "wxpay", "channel": "jsapi", "orderId": order.id,
                    "amount": order.amount, "payParams": params}
        else:
            resp = await wxpay.native_prepay(order.id, description, amount_fen)
            code_url = resp.get("code_url", "")
            if not code_url:
                raise wxpay.WxPayError("微信未返回 code_url")
            rec.code_url = code_url[:512]
            rec.raw = json.dumps(resp, ensure_ascii=False)[:2000]
            data = {"mode": "wxpay", "channel": "native", "orderId": order.id,
                    "amount": order.amount, "codeUrl": code_url}
    except wxpay.WxPayNotConfigured as exc:
        rec.status = "失败"
        rec.note = str(exc)[:255]
        db.commit()
        raise ApiError(str(exc), 50331, 503) from exc
    except wxpay.WxPayError as exc:
        rec.status = "失败"
        rec.note = f"{exc.message}{(' ' + exc.detail) if exc.detail else ''}"[:255]
        db.commit()
        raise ApiError(f"发起支付失败：{exc.message}", 50230, 502) from exc

    db.commit()
    return ok(data, request)


def _ack(success: bool, message: str, status_code: int = 200) -> JSONResponse:
    body = {"code": "SUCCESS" if success else "FAIL", "message": message}
    return JSONResponse(status_code=status_code, content=body)


@router.post("/notify")
async def pay_notify(request: Request, db: Session = Depends(get_db)):
    """微信支付结果回调：验签 → 解密 → 幂等改单。

    微信要求必须返回 {"code":"SUCCESS"} 且 HTTP 200，否则会持续重试。
    """
    raw = await request.body()
    try:
        plain = wxpay.verify_notify(dict(request.headers), raw)
    except wxpay.WxPayNotConfigured as exc:
        logger.error("pay notify 无法验签（未配置公钥）：%s", exc)
        return _ack(False, str(exc)[:120], 500)
    except wxpay.WxPayError as exc:
        logger.warning("pay notify 验签失败：%s", exc)
        return _ack(False, str(exc)[:120], 400)

    event = plain.get("_event_type") or ""
    out_trade_no = str(plain.get("out_trade_no") or "")

    # ---- 支付成功 ----
    if plain.get("trade_state") == "SUCCESS" or event.endswith("TRANSACTION.SUCCESS"):
        rec = (
            db.query(PayRecord)
            .filter(PayRecord.out_trade_no == out_trade_no)
            .order_by(PayRecord.created_at.desc())
            .first()
        )
        order = db.get(Order, rec.order_id) if rec else db.get(Order, out_trade_no)
        if not order:
            logger.error("pay notify: 找不到订单 out_trade_no=%s", out_trade_no)
            return _ack(True, "订单不存在，已忽略")   # 不再重试，留日志人工查

        paid_fen = int((plain.get("amount") or {}).get("total") or 0)
        expect_fen = wxpay.yuan_to_fen(order.amount)

        if order.status in PAID_STATES:
            if rec and rec.status != "已支付":
                rec.status, rec.paid_at = "已支付", rec.paid_at or _now()
                db.commit()
            return _ack(True, "已处理")   # 幂等：重复推送不再改单

        if paid_fen and paid_fen != expect_fen:
            logger.error(
                "pay notify 金额不匹配 order=%s 回调=%s 订单=%s", order.id, paid_fen, expect_fen
            )
            if rec:
                rec.note = f"金额不一致：回调 {paid_fen} 分 / 订单 {expect_fen} 分，需人工核对"[:255]
                db.commit()
            return _ack(True, "金额不一致，已记录待人工核对")

        if order.status != "待付款":
            logger.warning("pay notify: 订单 %s 状态为 %s，不按已付款处理", order.id, order.status)
            return _ack(True, "状态不可支付，已忽略")

        order.status = "已付款"
        if rec:
            rec.status = "已支付"
            rec.transaction_id = str(plain.get("transaction_id") or "")
            rec.paid_at = _now()
            rec.raw = json.dumps(plain, ensure_ascii=False)[:2000]
        db.commit()
        logger.info("pay notify: 订单 %s 已付款", order.id)
        return _ack(True, "成功")

    # ---- 退款成功 ----
    if event.endswith("REFUND.SUCCESS") or plain.get("refund_status") == "SUCCESS":
        rec = (
            db.query(PayRecord)
            .filter(PayRecord.out_trade_no == out_trade_no)
            .order_by(PayRecord.created_at.desc())
            .first()
        )
        order = db.get(Order, rec.order_id) if rec else db.get(Order, out_trade_no)
        if not order:
            return _ack(True, "订单不存在，已忽略")
        if order.status == "已退款":
            return _ack(True, "已处理")
        if "已退款" in TRANSITIONS.get(order.status, set()):
            order.status = "已退款"
        else:
            logger.warning("退款回调但订单 %s 状态为 %s，仅标记记录", order.id, order.status)
        if rec:
            rec.status = "已退款"
        db.commit()
        return _ack(True, "成功")

    logger.info("pay notify: 未处理的事件 %s", event)
    return _ack(True, "已忽略")


@router.post("/mock-pay")
def mock_pay(payload: MockPayIn, request: Request, db: Session = Depends(get_db)):
    """演示支付：仅在未配置商户号时可用，绝不产生真实扣款。"""
    if settings.pay_mode != "mock":
        raise ApiError("真实微信支付已启用，禁止使用演示支付", 40320, 403)
    order = db.get(Order, payload.orderId)
    if not order:
        raise ApiError("订单不存在", 40420, 404)
    if order.status != "待付款":
        raise ApiError(f"订单当前是「{order.status}」，不能支付", 40920, 409)

    rec = _latest(db, order.id)
    if not rec or rec.channel != "mock":
        rec = PayRecord(
            id=f"pay-{uuid.uuid4().hex[:12]}",
            order_id=order.id,
            out_trade_no=order.id,
            channel="mock",
            amount_fen=wxpay.yuan_to_fen(order.amount),
            status="待支付",
            client_id=(payload.clientId or order.client_id)[:64],
            note="演示支付：未配置商户号，不产生真实扣款",
        )
        db.add(rec)

    order.status = "已付款"
    rec.status = "已支付"
    rec.paid_at = _now()
    rec.note = "演示支付（mock）：未对接微信商户号，无真实资金流水"
    db.commit()
    db.refresh(order)
    return ok(
        {
            "mode": "mock",
            "orderId": order.id,
            "orderStatus": order.status,
            "amount": order.amount,
            "record": _out(rec),
            "warning": "这是演示支付：订单已标记为已付款，但没有真实扣款。接入商户号后该入口会自动关闭。",
        },
        request,
    )


@router.post("/refund")
async def request_refund(payload: RefundIn, request: Request, db: Session = Depends(get_db)):
    """申请退款：真实模式走微信退款接口，成功后置「退款中」，等回调置「已退款」。"""
    order = db.get(Order, payload.orderId)
    if not order:
        raise ApiError("订单不存在", 40420, 404)
    if order.status not in REFUNDABLE:
        raise ApiError(f"订单当前是「{order.status}」，不支持退款", 40922, 409)
    if "退款中" not in TRANSITIONS.get(order.status, set()):
        raise ApiError(f"状态机不允许 {order.status} → 退款中", 40901, 409)

    total_fen = wxpay.yuan_to_fen(order.amount)

    if settings.pay_mode == "mock":
        order.status = "已退款"
        rec = _latest(db, order.id)
        if rec:
            rec.status = "已退款"
            rec.note = "演示退款：未对接微信，无真实资金退回"
        db.commit()
        return ok(
            {
                "mode": "mock",
                "orderId": order.id,
                "orderStatus": order.status,
                "warning": "演示退款：订单已置为已退款，但没有真实资金退回。",
            },
            request,
        )

    rec = _latest(db, order.id)
    if not rec or not rec.transaction_id:
        raise ApiError("找不到这笔订单的支付流水，无法退款", 40923, 409)

    try:
        resp = await wxpay.refund(
            out_trade_no=rec.out_trade_no,
            out_refund_no=f"r{order.id}-{int(time.time())}"[:64],
            refund_fen=total_fen,
            total_fen=total_fen,
            reason=payload.reason,
        )
    except wxpay.WxPayNotConfigured as exc:
        raise ApiError(str(exc), 50331, 503) from exc
    except wxpay.WxPayError as exc:
        raise ApiError(f"发起退款失败：{exc.message}", 50231, 502) from exc

    order.status = "退款中"
    rec.status = "退款中"
    rec.raw = json.dumps(resp, ensure_ascii=False)[:2000]
    db.commit()
    return ok(
        {
            "mode": "wxpay",
            "orderId": order.id,
            "orderStatus": order.status,
            "refundId": resp.get("refund_id", ""),
            "tip": "退款已提交，最终状态以微信退款回调为准",
        },
        request,
    )
