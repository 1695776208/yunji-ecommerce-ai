"""微信支付 API v3 服务层（JSAPI / Native / 退款 / 回调验签 / code2session）。

关键规矩（写错就会「本地看着成功、线上对不上账」）：
1. **金额只用整数分**。元→分必须走 Decimal，不能 `int(amount * 100)`，
   浮点会把它算成 1999 而不是 2000。
2. **签名串的 URL 必须含 query**，且四段固定顺序、末尾带换行。
3. **回调必须验签后再解密**，不能只解析 body —— 否则任何人都能伪造「支付成功」。
4. 解密是 AES-256-GCM：key = APIv3 密钥，nonce 12 字节，associated_data 当 AAD。
5. 未配置齐全时抛 WxPayNotConfigured，让上层返回「未配置」而不是 500。

本模块不碰数据库，只做协议；落库与状态机在 api/pay.py。
"""
from __future__ import annotations

import base64
import json
import logging
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509 import load_pem_x509_certificate

from app.config import settings

logger = logging.getLogger(__name__)


class WxPayNotConfigured(Exception):
    pass


class WxPayError(Exception):
    def __init__(self, message: str, code: str = "", detail: str = "", status: int = 0):
        self.message = message
        self.code = code
        self.detail = detail
        self.status = status
        super().__init__(message)


# ---------- 金额 ----------
def yuan_to_fen(amount: Any) -> int:
    """元 → 分。非法/负数一律 0，绝不四舍五入出一个「看着差不多」的金额。"""
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return 0
    if value <= 0:
        return 0
    return int(value.quantize(Decimal("0.01")).scaleb(2).to_integral_value())


def fen_to_yuan(fen: Any) -> float:
    try:
        return round(int(fen) / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


# ---------- 密钥 ----------
def _private_key():
    if not settings.wxpay_configured:
        raise WxPayNotConfigured(
            "微信支付未配置齐全，缺：" + "、".join(settings.pay_blockers)
        )
    path = settings.wxpay_private_key_file
    try:
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    except Exception as exc:  # noqa: BLE001
        raise WxPayError(f"商户私钥加载失败：{str(exc)[:100]}") from exc


def _verify_key():
    """回调验签公钥：优先进「微信支付公钥」，其次平台证书。"""
    path = settings.wxpay_verify_file
    if not path:
        raise WxPayNotConfigured(
            "未配置回调验签公钥：填 WXPAY_PUBLIC_KEY_PATH（微信支付公钥）"
            "或 WXPAY_PLATFORM_CERT_PATH（平台证书）"
        )
    raw = path.read_bytes()
    try:
        return load_pem_x509_certificate(raw).public_key()   # 平台证书
    except Exception:  # noqa: BLE001  不是证书，当公钥
        try:
            return serialization.load_pem_public_key(raw)
        except Exception as exc:  # noqa: BLE001
            raise WxPayError(f"验签公钥加载失败：{str(exc)[:100]}") from exc


# ---------- 签名 ----------
def sign_text(message: str) -> str:
    """RSA-SHA256 签名，返回 base64。"""
    signature = _private_key().sign(
        message.encode("utf-8"), padding.PKCS1v15(), hashes.SHA256()
    )
    return base64.b64encode(signature).decode()


def build_authorization(method: str, url_path: str, body: str) -> str:
    """构造 Authorization 头。url_path 必须含 query（微信按它验签）。"""
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex.upper()
    message = f"{method}\n{url_path}\n{timestamp}\n{nonce}\n{body}\n"
    signature = sign_text(message)
    return (
        f'WECHATPAY2-SHA256-RSA2048 mchid="{settings.WXPAY_MCHID}",'
        f'nonce_str="{nonce}",signature="{signature}",'
        f'timestamp="{timestamp}",serial_no="{settings.WXPAY_CERT_SERIAL}"'
    )


def build_jsapi_pay_params(prepay_id: str, appid: str) -> dict:
    """小程序 wx.requestPayment 需要的五个参数。"""
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex.upper()
    package = f"prepay_id={prepay_id}"
    message = f"{appid}\n{timestamp}\n{nonce}\n{package}\n"
    return {
        "timeStamp": timestamp,
        "nonceStr": nonce,
        "package": package,
        "signType": "RSA",
        "paySign": sign_text(message),
    }


# ---------- 请求 ----------
async def _request(method: str, url_path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) if payload is not None else ""
    headers = {
        "Authorization": build_authorization(method, url_path, body),
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "eshop-ai/1.0 (python-httpx)",
    }
    try:
        async with httpx.AsyncClient(
            base_url=settings.WXPAY_API_BASE, timeout=settings.WXPAY_TIMEOUT
        ) as client:
            resp = await client.request(method, url_path, content=body or None, headers=headers)
    except Exception as exc:  # noqa: BLE001
        raise WxPayError(f"请求微信支付失败：{str(exc)[:120]}") from exc

    if resp.status_code >= 400:
        try:
            err = resp.json()
        except Exception:  # noqa: BLE001
            err = {"message": resp.text[:200]}
        raise WxPayError(
            f"微信支付返回错误：{err.get('message') or resp.text[:120]}",
            code=str(err.get("code") or ""),
            detail=str(err.get("detail") or "")[:200],
            status=resp.status_code,
        )
    try:
        return resp.json() if resp.content else {}
    except Exception as exc:  # noqa: BLE001
        raise WxPayError(f"微信支付返回不是 JSON：{resp.text[:120]}") from exc


# ---------- 下单 ----------
async def jsapi_prepay(
    out_trade_no: str, description: str, amount_fen: int, openid: str
) -> dict:
    if not settings.WXPAY_NOTIFY_URL:
        raise WxPayNotConfigured(
            "未配置支付回调地址 WXPAY_NOTIFY_URL（必须是公网可访问的 https 地址），"
            "微信不接受空回调，无法下单"
        )
    if not openid:
        raise WxPayError("缺少 openid：小程序需先 wx.login 换 openid 才能走 JSAPI 支付")
    if amount_fen <= 0:
        raise WxPayError("支付金额必须大于 0")

    return await _request(
        "POST",
        "/v3/pay/transactions/jsapi",
        {
            "appid": settings.WX_APPID,
            "mchid": settings.WXPAY_MCHID,
            "description": description[:127],
            "out_trade_no": out_trade_no,
            "notify_url": settings.WXPAY_NOTIFY_URL,
            "amount": {"total": amount_fen, "currency": "CNY"},
            "payer": {"openid": openid},
        },
    )


async def native_prepay(out_trade_no: str, description: str, amount_fen: int) -> dict:
    """PC 扫码支付，返回 code_url（前端转二维码）。"""
    if not settings.WXPAY_NOTIFY_URL:
        raise WxPayNotConfigured("未配置 WXPAY_NOTIFY_URL，无法下单")
    if amount_fen <= 0:
        raise WxPayError("支付金额必须大于 0")
    return await _request(
        "POST",
        "/v3/pay/transactions/native",
        {
            "appid": settings.WX_APPID,
            "mchid": settings.WXPAY_MCHID,
            "description": description[:127],
            "out_trade_no": out_trade_no,
            "notify_url": settings.WXPAY_NOTIFY_URL,
            "amount": {"total": amount_fen, "currency": "CNY"},
        },
    )


async def query_order(out_trade_no: str) -> dict:
    """主动查单：回调丢失时兜底对齐状态。"""
    return await _request(
        "GET",
        f"/v3/pay/transactions/out-trade-no/{out_trade_no}?mchid={settings.WXPAY_MCHID}",
    )


async def close_order(out_trade_no: str) -> dict:
    return await _request(
        "POST",
        f"/v3/pay/transactions/out-trade-no/{out_trade_no}/close",
        {"mchid": settings.WXPAY_MCHID},
    )


async def refund(
    out_trade_no: str, out_refund_no: str, refund_fen: int, total_fen: int, reason: str = ""
) -> dict:
    if refund_fen <= 0 or total_fen <= 0:
        raise WxPayError("退款金额与订单金额都必须大于 0")
    if refund_fen > total_fen:
        raise WxPayError("退款金额不能超过订单金额")
    payload: dict[str, Any] = {
        "out_trade_no": out_trade_no,
        "out_refund_no": out_refund_no,
        "amount": {"refund": refund_fen, "total": total_fen, "currency": "CNY"},
    }
    if reason:
        payload["reason"] = reason[:80]
    return await _request("POST", "/v3/refund/domestic/refunds", payload)


# ---------- 回调 ----------
def verify_notify(headers: dict, body: bytes) -> dict:
    """验签 + 解密回调报文，返回 resource 明文 dict。

    签名串：`timestamp\\nnonce\\nbody\\n`，body 必须是原始字节（不能被重新序列化）。
    """
    lowered = {str(k).lower(): v for k, v in headers.items()}
    timestamp = str(lowered.get("wechatpay-timestamp") or "")
    nonce = str(lowered.get("wechatpay-nonce") or "")
    signature = str(lowered.get("wechatpay-signature") or "")
    serial = str(lowered.get("wechatpay-serial") or "")

    if not (timestamp and nonce and signature):
        raise WxPayError("回调缺少签名头（wechatpay-timestamp/nonce/signature）")
    if serial and settings.WXPAY_PUBLIC_KEY_ID and serial != settings.WXPAY_PUBLIC_KEY_ID:
        raise WxPayError(
            f"回调公钥 ID 不匹配：收到 {serial}，配置的是 {settings.WXPAY_PUBLIC_KEY_ID}"
        )
    # 时间戳容差 5 分钟，防重放
    try:
        if abs(int(time.time()) - int(timestamp)) > 300:
            raise WxPayError("回调时间戳超出 5 分钟容差，可能是重放请求")
    except ValueError as exc:
        raise WxPayError("回调时间戳格式非法") from exc

    message = f"{timestamp}\n{nonce}\n".encode() + body + b"\n"
    try:
        _verify_key().verify(
            base64.b64decode(signature), message, padding.PKCS1v15(), hashes.SHA256()
        )
    except InvalidSignature as exc:
        raise WxPayError("回调验签失败：签名不匹配，拒绝处理") from exc
    except WxPayNotConfigured:
        raise
    except Exception as exc:  # noqa: BLE001
        raise WxPayError(f"回调验签异常：{str(exc)[:100]}") from exc

    try:
        envelope = json.loads(body.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise WxPayError("回调报文不是合法 JSON") from exc

    resource = envelope.get("resource") or {}
    plain = decrypt_resource(resource)
    plain["_event_type"] = envelope.get("event_type", "")
    plain["_id"] = envelope.get("id", "")
    return plain


def decrypt_resource(resource: dict) -> dict:
    """AES-256-GCM 解密回调里的 resource。"""
    key = settings.WXPAY_API_V3_KEY
    if len(key) != 32:
        raise WxPayNotConfigured("WXPAY_API_V3_KEY 必须是 32 位字符")
    nonce = str(resource.get("nonce") or "")
    ciphertext = resource.get("ciphertext")
    aad = str(resource.get("associated_data") or "")
    if not nonce or not ciphertext:
        raise WxPayError("回调 resource 缺少 nonce 或 ciphertext")
    try:
        plain = AESGCM(key.encode("utf-8")).decrypt(
            nonce.encode("utf-8"), base64.b64decode(ciphertext), aad.encode("utf-8")
        )
    except InvalidTag as exc:
        raise WxPayError("回调解密失败：APIv3 密钥不正确或报文被篡改") from exc
    try:
        return json.loads(plain.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise WxPayError("回调明文不是合法 JSON") from exc


# ---------- 小程序登录 ----------
async def code2session(code: str) -> dict:
    """wx.login 的 code 换 openid。这不是支付接口，但 JSAPI 支付离不开它。"""
    if not settings.wx_login_configured:
        raise WxPayNotConfigured(
            "未配置小程序凭据：请在 server/.env 填 WX_APPID 与 WX_APP_SECRET"
        )
    try:
        async with httpx.AsyncClient(timeout=settings.WXPAY_TIMEOUT) as client:
            resp = await client.get(
                "https://api.weixin.qq.com/sns/jscode2session",
                params={
                    "appid": settings.WX_APPID,
                    "secret": settings.WX_APP_SECRET,
                    "js_code": code,
                    "grant_type": "authorization_code",
                },
            )
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WxPayError(f"code2session 请求失败：{str(exc)[:100]}") from exc

    if data.get("errcode"):
        raise WxPayError(
            f"code2session 失败：{data.get('errmsg')}（errcode={data.get('errcode')}）",
            code=str(data.get("errcode")),
        )
    if not data.get("openid"):
        raise WxPayError("code2session 未返回 openid")
    return data


def status() -> dict:
    """给前端/health 的能力探测。"""
    return {
        "mode": settings.pay_mode,
        "configured": settings.wxpay_configured,
        "blockers": settings.pay_blockers,
        "appid": settings.WX_APPID,
        "mchid": settings.WXPAY_MCHID,
        "notifyUrl": settings.WXPAY_NOTIFY_URL,
        "ttlMinutes": settings.PAY_TTL_MINUTES,
        "tip": (
            "微信支付已就绪"
            if settings.wxpay_configured
            else "当前为演示支付（mock）：不会产生真实扣款，有商户号后在 server/.env 补齐即可切真实支付"
        ),
    }
