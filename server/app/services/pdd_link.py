"""拼多多链接解析（无开放平台凭据时的降级通道）。

能力边界要说清楚：这是「尽力而为」的抓取，不是官方接口。
- 能从分享文本 / 短链 / 商品页链接里稳定拿到 `goods_id`；
- 能否拿到标题价格，取决于拼多多 H5 页面是否对本次请求做了反爬拦截。
- **拿不到就如实报错**，绝不返回编造的标题/价格 —— 用户宁可看到「解析失败」，
  也不要导入一条假数据到商品库。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
GOODS_ID_RE = re.compile(r"(?:goods_id|goodsId|gid)=(\d{5,})")
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
SHORT_HOSTS = ("p.pinduoduo.com", "pdd.cn", "pinduoduo.com/s/", "yangkeduo.com/s/")

# 反爬 / 风控页特征
BLOCK_MARKERS = (
    "访问异常", "拒绝访问", "请开启JavaScript", "验证码", "安全验证",
    "captcha", "verify", "risk",
)


class LinkParseError(Exception):
    def __init__(self, message: str, hint: str = ""):
        self.message = message
        self.hint = hint
        super().__init__(message)


# ---------- 纯函数（可单测） ----------
def extract_url(text: str) -> str:
    """从分享文本里抠出第一个链接。拼多多口令常混中文和表情，只认 http(s)。"""
    match = URL_RE.search(text or "")
    return match.group(0).rstrip(".,;，。、）)】]") if match else ""


def extract_goods_id(url: str) -> str:
    """从完整链接 / 短链里取 goods_id；取不到返回空串。"""
    if not url:
        return ""
    match = GOODS_ID_RE.search(url)
    if match:
        return match.group(1)
    # 极少数链接把 id 放在路径里：/goods/123456789.html
    match = re.search(r"/goods/(\d{5,})", url)
    return match.group(1) if match else ""


def _extract_json_after(html: str, marker: str) -> dict | None:
    """取 `marker=` 后面那段 JSON 对象（大括号配平，不依赖正则贪婪）。"""
    idx = html.find(marker)
    if idx < 0:
        return None
    start = html.find("{", idx)
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for pos in range(start, len(html)):
        ch = html[pos]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = html[start : pos + 1]
                try:
                    return json.loads(chunk)
                except json.JSONDecodeError:
                    return None
    return None


def _find_goods_node(node: Any, depth: int = 0) -> dict | None:
    """在 rawData 里递归找商品节点：同时含「名字」和「ID」的那个 dict。"""
    if depth > 8:
        return None
    if isinstance(node, dict):
        keys = set(node.keys())
        has_name = bool(keys & {"goodsName", "goods_name"})
        has_id = bool(keys & {"goodsID", "goods_id", "goodsId"})
        if has_name and has_id:
            return node
        for value in node.values():
            found = _find_goods_node(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for item in node[:20]:
            found = _find_goods_node(item, depth + 1)
            if found:
                return found
    return None


def _fen(value: Any) -> float:
    try:
        fen = int(value)
    except (TypeError, ValueError):
        return 0.0
    return round(fen / 100.0, 2) if fen > 0 else 0.0


def _first_value(node: dict, names: tuple[str, ...]) -> Any:
    for name in names:
        if node.get(name) not in (None, "", 0):
            return node[name]
    return None


def parse_goods_page(html: str) -> dict:
    """从 H5 商品页 HTML 里解析出商品信息。解析不出关键字段就抛 LinkParseError。"""
    if not html:
        raise LinkParseError("页面是空的")

    lowered = html[:20000].lower()
    if any(m.lower() in lowered for m in BLOCK_MARKERS) and "goodsname" not in lowered:
        raise LinkParseError(
            "拼多多返回了验证/风控页面",
            hint="该通道受拼多多反爬限制，请稍后重试，或改用开放平台 API / 手动录入",
        )

    raw = _extract_json_after(html, "window.rawData") or _extract_json_after(
        html, "rawData ="
    )
    if not raw:
        raise LinkParseError(
            "页面结构里找不到 window.rawData",
            hint="拼多多改版或该链接不是商品页；可复制带 goods_id 的完整链接再试",
        )

    goods = _find_goods_node(raw)
    if not goods:
        raise LinkParseError("页面数据里没有商品节点（可能是店铺页/活动页，不是单品页）")

    title = str(_first_value(goods, ("goodsName", "goods_name")) or "").strip()
    if not title:
        raise LinkParseError("解析到了商品节点，但标题为空")

    goods_id = str(_first_value(goods, ("goodsID", "goods_id", "goodsId")) or "")
    image = str(
        _first_value(goods, ("hdThumbUrl", "thumbUrl", "hdThumb_url", "imageUrl")) or ""
    )
    price = _fen(
        _first_value(
            goods,
            ("minOnSaleGroupPrice", "minOnSaleNormalPrice", "minGroupPrice", "groupPrice"),
        )
    )
    normal = _fen(_first_value(goods, ("minOnSaleNormalPrice", "marketPrice", "normalPrice")))
    sales_tip = str(_first_value(goods, ("sideSalesTip", "salesTip", "soldQuantity")) or "")

    warnings: list[str] = []
    if not price:
        warnings.append("页面未暴露拼单价，导入后需手动填成本价")
    if not image:
        warnings.append("页面未暴露主图，导入后需手动上传")

    return {
        "goodsId": goods_id,
        "goodsSign": "",
        "title": title,
        "image": image,
        "images": [],
        "price": price,
        "normalPrice": normal,
        "coupon": 0.0,
        "salesTip": sales_tip,
        "mall": str(_first_value(goods, ("mallName", "mall_name")) or ""),
        "category": "",
        "sourceUrl": (
            f"https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}" if goods_id else ""
        ),
        "platform": "拼多多",
        "warnings": warnings,
        "raw": {"source": "link", "goods_id": goods_id},
    }


# ---------- 网络 ----------
async def _expand_short_url(url: str, timeout: float) -> str:
    """短链（p.pinduoduo.com/xxx）跟随跳转拿到最终地址。"""
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": MOBILE_UA})
            return str(resp.url)
    except Exception as exc:  # noqa: BLE001
        raise LinkParseError(f"短链展开失败：{str(exc)[:80]}") from exc


async def resolve(text: str, timeout: float = 15.0) -> dict:
    """入口：吃一段分享文本 / 链接，吐一条归一化商品。"""
    text = (text or "").strip()
    if not text:
        raise LinkParseError("请粘贴拼多多商品链接或分享文案")

    url = extract_url(text)
    if not url:
        # 也接受用户直接贴一串纯数字 goods_id
        digits = re.fullmatch(r"\s*(\d{6,})\s*", text)
        if digits:
            url = f"https://mobile.yangkeduo.com/goods.html?goods_id={digits.group(1)}"
        else:
            raise LinkParseError(
                "这段文字里找不到链接",
                hint="复制拼多多 App 的「分享 → 复制链接」内容，或商品页地址栏完整 URL",
            )

    goods_id = extract_goods_id(url)
    if not goods_id and any(h in url for h in SHORT_HOSTS):
        url = await _expand_short_url(url, timeout)
        goods_id = extract_goods_id(url)

    if not goods_id:
        raise LinkParseError(
            "链接里没有 goods_id",
            hint="请打开商品详情页再复制链接（形如 goods.html?goods_id=123456789）",
        )

    page_url = f"https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}"
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(
                page_url,
                headers={
                    "User-Agent": MOBILE_UA,
                    "Referer": "https://mobile.yangkeduo.com/",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                },
            )
    except Exception as exc:  # noqa: BLE001
        raise LinkParseError(f"抓取商品页失败：{str(exc)[:80]}") from exc

    if resp.status_code in (403, 412, 429):
        raise LinkParseError(
            f"拼多多拒绝了本次请求（HTTP {resp.status_code}）",
            hint="该通道受反爬限制。建议配置开放平台 API，或手动录入该商品",
        )

    item = parse_goods_page(resp.text)
    item["goodsId"] = item["goodsId"] or goods_id
    item["sourceUrl"] = page_url
    return item
