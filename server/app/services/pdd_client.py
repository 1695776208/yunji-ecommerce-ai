"""拼多多开放平台客户端（多多客商品采集）。

签名规则（官方文档 · 网关 https://gw-api.pinduoduo.com/api/router）：
    1. 除 sign 外的全部请求参数按参数名 ASCII 升序排序；
    2. 拼成 `secret + k1v1k2v2... + secret`（key 与 value 直接相连，无分隔符）；
    3. MD5 后转大写。
请求方式 POST，application/x-www-form-urlencoded。

设计原则：
- **不编造**：接口没返回的字段一律留空，不从标题里猜规格、不拿原价冒充券后价。
- **金额单位统一在边界处转换**：拼多多返回「分」，本模块出口一律「元」，避免上游再除一次。
- **未配置即抛 PddNotConfigured**：让 API 层返回「未配置」而不是 500，前端才能给出可操作提示。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class PddNotConfigured(Exception):
    """没填 PDD_CLIENT_ID / PDD_CLIENT_SECRET。"""


class PddError(Exception):
    """开放平台返回 error_response，或网络/解析失败。"""

    def __init__(
        self,
        message: str,
        code: int = 0,
        sub_code: str = "",
        http_status: int = 0,
        hint: str = "",
    ):
        self.message = message
        self.code = code
        self.sub_code = sub_code
        self.http_status = http_status
        self.hint = hint
        super().__init__(message)


# ---------- 签名 ----------
def _param_value(value: Any) -> str:
    """参数值转字符串。布尔必须转 "true"/"false"，否则签名与网关不一致。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def sign(params: dict[str, Any], secret: str) -> str:
    """拼多多 MD5 签名。params 里不要包含 sign 本身。"""
    items = sorted((k, _param_value(v)) for k, v in params.items() if k != "sign")
    raw = secret + "".join(f"{k}{v}" for k, v in items) + secret
    return hashlib.md5(raw.encode("utf-8")).hexdigest().upper()


# ---------- 金额 ----------
def fen_to_yuan(value: Any) -> float:
    """分 → 元。接口给的是整数分；脏数据（None/空串/负数）一律归 0，不猜。"""
    try:
        fen = int(value)
    except (TypeError, ValueError):
        return 0.0
    if fen < 0:
        return 0.0
    return round(fen / 100.0, 2)


# ---------- 错误提示 ----------
_HINT_BY_SUBCODE = {
    "10001": "参数不合法，检查关键词是否为空、页码是否超范围",
    "20001": "缺少必要参数",
    "30001": "签名校验失败：检查 PDD_CLIENT_SECRET 是否与后台一致（注意首尾空格）",
    "40001": "client_id 无效或应用未生效",
    "50001": "接口权限不足：该应用未申请「多多客商品搜索」权限，需在开放平台申请后重试",
    "52001": "调用频率超限，请降低并发或稍后再试",
    "70001": "推广位 PID 无效",
    "90001": "当前账号无该接口的推广权限",
}


def _raise_from_error(payload: dict) -> None:
    err = payload.get("error_response") or {}
    code = err.get("error_code") or 0
    msg = str(err.get("error_msg") or "拼多多接口返回错误")
    sub = str(err.get("sub_msg") or "")
    hint = _HINT_BY_SUBCODE.get(str(code), "")
    combined = msg + sub
    lower = combined.lower()
    # 50001 同时用于「无接口权限」和「多多进宝账号未绑定 clientId」两种原因，
    # 只看错误码会给出误导性提示，必须按错误文案分流。
    if "授权备案" in combined or "custom_parameters" in lower or "pid/custom" in lower:
        hint = (
            "拼多多账号维度的「授权备案」未完成，不是接口权限不足，也不是 PID 填错。"
            "调用 GET /api/collect/pdd/authority 生成备案链接，"
            "用将来收佣金的那个多多进宝账号打开并点「确认授权」；"
            "生效有几十秒延迟，授权后再重试搜索。"
        )
    elif "参数校验失败" in combined:
        hint = (
            "请求参数不符合拼多多网关要求（例如 pageSize 必须为 10-100）："
            "检查关键词、排序与分页参数；本项目已自动把每页条数钳制到 10-100。"
        )
    elif "非多多客" in combined or "duoid" in lower or "绑定clientid" in lower:
        hint = (
            "多多客账号未绑定开放平台 clientId：打开 "
            "https://jinbao.pinduoduo.com/third-party/rank，用与开放平台同一手机号登录并绑定该 clientId。"
            "该绑定不支持解绑，填错需换号重绑。"
        )
    elif not hint and "sign" in lower:
        hint = _HINT_BY_SUBCODE["30001"]
    raise PddError(
        message=f"{msg}{('：' + sub) if sub else ''}（error_code={code}）",
        code=int(code) if str(code).isdigit() else 0,
        sub_code=str(err.get("sub_code") or ""),
        hint=hint,
    )


# ---------- 网关调用 ----------
async def _call(type_: str, biz: dict[str, Any], timeout: float | None = None) -> dict:
    if not settings.pdd_configured:
        raise PddNotConfigured(
            "未配置拼多多开放平台：请在 server/.env 填 PDD_CLIENT_ID 与 PDD_CLIENT_SECRET"
        )

    params: dict[str, Any] = {
        "type": type_,
        "client_id": settings.PDD_CLIENT_ID,
        "timestamp": str(int(time.time())),
        "data_type": "JSON",
        "version": "V1",
    }
    params.update({k: v for k, v in biz.items() if v is not None and v != ""})
    params["sign"] = sign(params, settings.PDD_CLIENT_SECRET)

    body = {k: _param_value(v) for k, v in params.items()}
    try:
        async with httpx.AsyncClient(
            timeout=timeout or settings.PDD_TIMEOUT, follow_redirects=True
        ) as client:
            resp = await client.post(settings.PDD_API_BASE, data=body)
    except Exception as exc:  # noqa: BLE001  网络层
        raise PddError(f"请求拼多多网关失败：{str(exc)[:120]}", hint="检查本机网络/代理") from exc

    if resp.status_code != 200:
        raise PddError(
            f"拼多多网关 HTTP {resp.status_code}",
            http_status=resp.status_code,
            hint="网关异常，稍后重试",
        )

    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise PddError(f"网关返回不是 JSON：{resp.text[:120]}") from exc

    if "error_response" in payload:
        logger.info("pdd error type=%s payload=%s", type_, str(payload)[:300])
        _raise_from_error(payload)

    key = f"{type_.replace('pdd.', '').replace('.', '_')}_response"
    if key not in payload:
        # 网关偶尔把 response 键名换成去掉下划线的形式，兜底取第一个 *_response
        for k, v in payload.items():
            if k.endswith("_response") and isinstance(v, dict):
                return v
        raise PddError(f"响应里找不到 {key}：{str(payload)[:200]}")
    return payload[key] or {}


# ---------- 归一化 ----------
def _goods_url(goods_id: str) -> str:
    return f"https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}" if goods_id else ""


def normalize_goods(raw: dict) -> dict:
    """把开放平台一条商品拍平成前端可用的结构。

    价格语义必须说清楚：
    - `price` 取 min_group_price（拼单价/券后团购价），是**参考零售价**；
    - `cost` 不在这里编造，交由导入时由用户决定（默认把 price 当成本参考）。
    """
    goods_id = str(raw.get("goods_id") or "")
    goods_sign = str(raw.get("goods_sign") or "")
    price = fen_to_yuan(raw.get("min_group_price"))
    normal = fen_to_yuan(raw.get("min_normal_price"))
    coupon = fen_to_yuan(raw.get("coupon_discount"))

    return {
        "goodsId": goods_id,
        "goodsSign": goods_sign,
        "title": str(raw.get("goods_name") or "").strip(),
        "image": str(raw.get("goods_thumbnail_url") or raw.get("goods_image_url") or ""),
        "images": raw.get("goods_gallery_urls") or [],
        "price": price,
        "normalPrice": normal,
        "coupon": coupon,
        "salesTip": str(raw.get("sales_tip") or ""),
        "mall": str(raw.get("mall_name") or ""),
        "category": str(raw.get("category_name") or ""),
        "sourceUrl": _goods_url(goods_id),
        "platform": "拼多多",
        # 原始返回留档：字段没映射上也不丢，导入时进 products.extra
        "raw": {
            "goods_id": goods_id,
            "goods_sign": goods_sign,
            "sales_tip": raw.get("sales_tip"),
            "min_group_price": raw.get("min_group_price"),
            "min_normal_price": raw.get("min_normal_price"),
            "coupon_discount": raw.get("coupon_discount"),
            "mall_name": raw.get("mall_name"),
        },
    }


# ---------- 业务接口 ----------
SORT_TYPES = {
    0: "综合排序",
    1: "佣金比例",
    2: "销量",
    3: "价格升序",
    4: "价格降序",
    5: "佣金降序",
}


async def search_goods(
    keyword: str, page: int = 1, page_size: int = 20, sort: int = 0, with_coupon: bool = False
) -> dict:
    """pdd.ddk.goods.search：关键词搜商品。"""
    keyword = (keyword or "").strip()
    if not keyword:
        raise PddError("关键词不能为空", hint="输入商品名，如「保温杯」")

    body = await _call(
        "pdd.ddk.goods.search",
        {
            "keyword": keyword,
            "page": max(int(page), 1),
            # 网关要求 page_size 在 10-100；小于 10 会被判参数错误，这里直接钳到合法区间
            "page_size": min(max(int(page_size), 10), 100),
            "sort_type": int(sort) if int(sort) in SORT_TYPES else 0,
            "with_coupon": bool(with_coupon),
            "pid": settings.PDD_PID or None,
        },
    )
    raw_list = body.get("goods_list") or []
    items = [normalize_goods(g) for g in raw_list]
    # 没有 goods_id 的条目无法判重、也无法生成链接，直接剔掉并在 note 里说明
    usable = [i for i in items if i["goodsId"]]
    return {
        "items": usable,
        "total": int(body.get("total_count") or len(usable)),
        "page": int(page),
        "pageSize": int(page_size),
        "dropped": len(items) - len(usable),
    }


async def goods_detail(goods_signs: list[str] | None = None, goods_ids: list[str] | None = None) -> list[dict]:
    """pdd.ddk.goods.detail：按 goods_sign（推荐）或 goods_id 批量取详情。"""
    signs = [s for s in (goods_signs or []) if s]
    ids = [s for s in (goods_ids or []) if s]
    if not signs and not ids:
        raise PddError("goods_sign_list 与 goods_id_list 至少给一个")

    body = await _call(
        "pdd.ddk.goods.detail",
        {
            "goods_sign_list": signs[:10] or None,
            "goods_id_list": ids[:10] or None,
            "pid": settings.PDD_PID or None,
        },
    )
    return [normalize_goods(g) for g in (body.get("goods_details") or [])]


def _find_url(node: Any) -> str:
    """从任意形状的响应里找出第一个 http(s) 链接。"""
    if isinstance(node, str):
        return node if node.startswith("http") else ""
    if isinstance(node, dict):
        for key in ("url", "mobile_url", "short_url", "mobile_short_url"):
            value = node.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in node.values():
            found = _find_url(value)
            if found:
                return found
    if isinstance(node, list):
        for value in node:
            found = _find_url(value)
            if found:
                return found
    return ""


async def authority_status() -> dict:
    """查询当前 PID 是否完成账号维度的授权备案（bind=1 即已备案）。"""
    pid = settings.PDD_PID
    if not pid:
        raise PddNotConfigured("未配置 PDD_PID：先填推广位 ID 再查询授权备案")
    last: PddError | None = None
    for key in ("pid", "p_id"):
        try:
            body = await _call("pdd.ddk.member.authority.query", {key: pid})
            bound = str(body.get("bind")) in ("1", "True", "true")
            return {"bound": bound, "pid": pid, "raw": body}
        except PddError as exc:
            last = exc
            if "参数" not in str(exc):
                raise
    raise PddError(
        "authority.query 的 pid 与 p_id 两种入参都被网关拒绝",
        hint=f"检查 PDD_PID 是否正确；网关原始提示：{str(last)[:160]}",
    )


async def authority_url(uid: str = "") -> str:
    """生成授权备案链接，必须用将来收佣金的拼多多账号打开并确认。"""
    if not settings.PDD_PID:
        raise PddNotConfigured("未配置 PDD_PID：先填推广位 ID 再生成备案链接")
    biz: dict[str, Any] = {
        "p_id_list": [settings.PDD_PID],
        "channel_type": 10,
        "generate_we_app": True,
        "generate_authority_url": True,
    }
    if uid.strip():
        biz["custom_parameters"] = json.dumps({"uid": uid.strip()}, ensure_ascii=False)
    body = await _call("pdd.ddk.rp.prom.url.generate", biz)
    url = _find_url(body)
    if not url:
        raise PddError(
            "备案链接已生成，但响应里没有可打开的 http(s) 地址",
            hint=f"原始响应：{str(body)[:200]}",
        )
    return url


def status() -> dict:
    """给前端看的能力探测，缺什么说清楚。"""
    missing = []
    if not settings.PDD_CLIENT_ID:
        missing.append("PDD_CLIENT_ID")
    if not settings.PDD_CLIENT_SECRET:
        missing.append("PDD_CLIENT_SECRET")
    return {
        "configured": settings.pdd_configured,
        "apiMode": "openapi" if settings.pdd_configured else "unconfigured",
        "missing": missing,
        "pid": settings.PDD_PID,
        "endpoint": settings.PDD_API_BASE,
        "sorts": [{"value": k, "label": v} for k, v in SORT_TYPES.items()],
        # 链接解析只在「能拿到未风控页面」时可用。实测拼多多对无签名请求有 anti_content 校验，
        # 多数请求会回验证页，所以这里明确标记为不可依赖，避免用户以为它是稳定通道。
        "linkMode": {
            "available": True,
            "reliable": False,
            "note": "链接解析受拼多多反爬限制：多数情况会返回验证页而失败。"
            "它只适合零星尝试，批量采集必须用开放平台 API。",
        },
        "tip": (
            "官方 API 已就绪，按关键词搜索走 pdd.ddk.goods.search"
            if settings.pdd_configured
            else "未配置开放平台凭据：只能用「粘贴链接」采集，且成功率不稳定。要批量搜索请在 "
            "server/.env 填 PDD_CLIENT_ID / PDD_CLIENT_SECRET（open.pinduoduo.com → 创建应用）"
        ),
    }
