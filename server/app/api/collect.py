"""拼多多商品采集与导入。

两条通道，一套落库逻辑：
- 官方开放平台（有 PDD_CLIENT_ID/SECRET）→ 关键词搜索、批量详情；
- 链接解析（无凭据时的降级）→ 粘贴分享文案/短链。

落库复用 Excel 导入那套字段语义：`external_id` 判重、`import_batch` 支持撤销、
主图下载到本地。采集到的价格是**参考零售价**，导入时按加价率换算成售价。
"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.config import settings
from app.db import get_db
from app.models import Product
from app.schemas import CollectImportIn, CollectLinkIn, CollectSearchIn
from app.services import excel_import, pdd_client, pdd_link

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/collect", tags=["采集"])

PDD_IMAGE_REFERER = "https://mobile.yangkeduo.com/"


def _map_pdd_error(exc: Exception) -> ApiError:
    """把服务层异常翻成前端能照做的提示，别让用户看到裸异常。"""
    if isinstance(exc, pdd_client.PddNotConfigured):
        return ApiError(str(exc), 50330, 503)
    if isinstance(exc, pdd_client.PddError):
        msg = str(exc)
        hint = getattr(exc, "hint", "")
        return ApiError(f"{msg}{('。' + hint) if hint else ''}"[:280], 50210, 502)
    if isinstance(exc, pdd_link.LinkParseError):
        hint = getattr(exc, "hint", "")
        return ApiError(f"{str(exc)}{('。' + hint) if hint else ''}"[:280], 40050, 400)
    return ApiError(f"采集失败：{str(exc)[:200]}", 50211, 502)


@router.get("/pdd/status")
def collect_status(request: Request):
    """采集能力探测：哪种通道可用、缺什么凭据。"""
    data = pdd_client.status()
    data["payMode"] = settings.pay_mode
    return ok(data, request)


@router.get("/pdd/callback")
def pdd_callback(request: Request):
    """多多客 OAuth 授权回调接入位。

    拼多多授权成功会把 code/state 追加到回调地址。当前选品只用 client_id/secret
    调商品查询接口，不依赖 access_token，因此这里只接收并记日志，不伪造授权成功，
    也不把 code 落库。将来要接授权时，在这个函数里用 code 换取 token。
    """
    qp = dict(request.query_params)
    code = qp.get("code", "")
    state = qp.get("state", "")
    err_code = qp.get("errCode", "")
    err_msg = qp.get("errMsg", "")
    if err_code or err_msg:
        logger.warning("pdd oauth callback error: %s %s", err_code, err_msg)
        return ok({"received": True, "authorized": False, "error": err_msg or err_code}, request)
    logger.info(
        "pdd oauth callback received: code=%s state=%s",
        "yes" if code else "no",
        state[:64],
    )
    return ok(
        {
            "received": True,
            "authorized": False,
            "note": "已接收授权码；当前选品无需 access_token，未换取 token。",
        },
        request,
    )


@router.get("/pdd/authority")
async def pdd_authority(request: Request):
    """查询/生成拼多多「授权备案」。

    已备案直接返回 bound=true；未备案则生成链接，必须用将来收佣金的
    多多进宝账号打开并点「确认授权」，几十秒后再重试搜索。
    """
    uid = request.query_params.get("uid", "")
    try:
        state = await pdd_client.authority_status()
        if state["bound"]:
            return ok(
                {"bound": True, "pid": state["pid"], "note": "授权备案已完成，可以直接采集。"},
                request,
            )
        url = await pdd_client.authority_url(uid)
        return ok(
            {
                "bound": False,
                "pid": state["pid"],
                "url": url,
                "note": "用将来收佣金的拼多多账号打开链接并点「确认授权」，几十秒后重试搜索。",
            },
            request,
        )
    except Exception as exc:  # noqa: BLE001  统一映射为可操作提示
        raise _map_pdd_error(exc)


@router.post("/pdd/search")
async def pdd_search(payload: CollectSearchIn, request: Request):
    """关键词搜索：只读，不落库。"""
    if not payload.keyword.strip():
        raise ApiError("关键词不能为空", 40044, 400)
    try:
        data = await pdd_client.search_goods(
            keyword=payload.keyword,
            page=payload.page,
            page_size=payload.pageSize,
            sort=payload.sort,
            with_coupon=payload.withCoupon,
        )
    except Exception as exc:  # noqa: BLE001
        raise _map_pdd_error(exc) from exc
    return ok(data, request)


@router.post("/pdd/link")
async def pdd_link_parse(payload: CollectLinkIn, request: Request):
    """粘贴链接/分享文案解析单条：只读，不落库。"""
    try:
        item = await pdd_link.resolve(payload.text)
    except Exception as exc:  # noqa: BLE001
        raise _map_pdd_error(exc) from exc
    return ok(item, request)


@router.post("/pdd/import")
async def pdd_import(payload: CollectImportIn, request: Request, db: Session = Depends(get_db)):
    """把用户勾选的商品落库。

    - markup：售价 = 采集参考价 × (1 + markup)，默认 0（不凭空加价）
    - onConflict：skip 保护手工改过的数据（默认），update 覆盖
    - downloadImages：主图落本地，避免图床防盗链导致前台裂图
    """
    if payload.onConflict not in ("skip", "update"):
        raise ApiError("onConflict 只能是 skip 或 update", 40024, 400)
    if payload.status not in ("在售", "下架"):
        raise ApiError("status 只能是 在售 或 下架", 40025, 400)
    if payload.markup < 0 or payload.markup > 10:
        raise ApiError("加价率需在 0 ~ 10（10 即 1000%）之间", 40026, 400)
    if payload.stock < 0:
        raise ApiError("库存不能为负", 40027, 400)
    if not payload.items:
        raise ApiError("没有勾选任何商品", 40045, 400)

    batch = excel_import.new_batch_id()
    items: list[dict] = []
    created = updated = skipped = failed = 0
    image_ok = image_failed = 0

    for item in payload.items:
        title = (item.title or "").strip()
        if not title:
            failed += 1
            items.append(
                {"goodsId": item.goodsId, "title": "", "action": "failed", "reason": "标题为空"}
            )
            continue

        external_id = (item.goodsId or item.goodsSign or "").strip()

        existing = None
        if external_id:
            existing = db.query(Product).filter(Product.external_id == external_id).first()
        if existing is None and item.sourceUrl:
            existing = db.query(Product).filter(Product.source_url == item.sourceUrl).first()
        if existing is None:
            existing = (
                db.query(Product)
                .filter(Product.title == title, Product.external_id == "")
                .first()
            )

        if existing and payload.onConflict == "skip":
            skipped += 1
            items.append(
                {
                    "goodsId": item.goodsId,
                    "title": title,
                    "action": "skipped",
                    "reason": f"已存在（{existing.id}），按 skip 策略跳过",
                    "productId": existing.id,
                }
            )
            continue

        image_note = ""
        image = ""
        if payload.downloadImages and item.image:
            image, image_note = await excel_import.download_image(
                item.image, settings.UPLOAD_DIR, referer=PDD_IMAGE_REFERER
            )
            if image:
                image_ok += 1
            else:
                image_failed += 1
                image = item.image   # 下载失败保留远程链接，至少前台还能显示

        cost = round(float(item.price or 0), 2)
        price = round(cost * (1 + payload.markup), 2)

        target = existing or Product(id=f"p-{uuid.uuid4().hex[:10]}")
        target.title = title[:255]
        target.image = image or target.image or ""
        target.platform = payload.platform
        target.price = price
        target.cost = cost
        target.stock = payload.stock
        target.status = payload.status
        target.source = "拼多多采集"
        target.external_id = external_id
        target.source_url = (item.sourceUrl or "")[:512]
        target.supplier = (item.mall or "")[:128]
        target.extra = excel_import.dump_extra(
            {
                "goodsId": item.goodsId,
                "goodsSign": item.goodsSign,
                "salesTip": item.salesTip,
                "normalPrice": item.normalPrice,
                "mall": item.mall,
                "collectedAt": _now(),
            }
        )
        if existing is None:
            target.import_batch = batch
        db.add(target)
        db.flush()

        if existing:
            updated += 1
            action, reason = "updated", f"覆盖已有商品 {existing.id}"
        else:
            created += 1
            action, reason = "created", ""

        items.append(
            {
                "goodsId": item.goodsId,
                "title": title,
                "action": action,
                "reason": reason,
                "productId": target.id,
                "image": target.image,
                "imageNote": image_note,
                "cost": cost,
                "price": price,
                "warning": "" if cost > 0 else "采集价为 0，商品已按你选的状态入库，需手动补价后才能上架",
            }
        )

    db.commit()
    return ok(
        {
            "batch": batch,
            "total": len(payload.items),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
            "imageOk": image_ok,
            "imageFailed": image_failed,
            "items": items,
        },
        request,
    )


def _now() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@router.delete("/pdd/import/{batch}")
def undo_collect_import(batch: str, request: Request, db: Session = Depends(get_db)):
    """撤销某次采集导入：只删该批次新建的，不动覆盖的老数据。"""
    rows = db.query(Product).filter(Product.import_batch == batch).all()
    if not rows:
        raise ApiError("该批次没有可撤销的商品（可能已被撤销过）", 40402, 404)
    titles = [r.title for r in rows]
    for row in rows:
        db.delete(row)
    db.commit()
    return ok({"batch": batch, "deleted": len(titles), "titles": titles}, request)
