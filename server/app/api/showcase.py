"""爆款海报 & 视频一键同步到微信小程序 API（支持首页爆款种草区 + 商品详情页挂载 + 幂等防重）。"""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import get_db
from app.models import MiniProgramShowcase, PosterAsset, Product, Storyboard, VideoTask
from app.services import storage

router = APIRouter(prefix="/showcase", tags=["小程序爆款橱窗"])

VALID_PLACEMENTS = {"home_feed", "home_banner", "product_gallery", "product_video"}


class ShowcasePublishIn(BaseModel):
    mediaType: Literal["poster", "video"]
    sourceId: str = ""
    productId: str = ""
    title: str = ""
    mediaUrl: str = ""
    coverUrl: str = ""
    placements: list[str] = Field(default_factory=lambda: ["home_feed", "product_gallery"])
    setAsProductCover: bool = False
    sortOrder: int = 100


def _to_out(row: MiniProgramShowcase) -> dict:
    return {
        "id": row.id,
        "mediaType": row.media_type,
        "sourceId": row.source_id,
        "productId": row.product_id,
        "productTitle": row.product_title,
        "title": row.title,
        "mediaUrl": row.media_url,
        "coverUrl": row.cover_url,
        "placement": row.placement,
        "sortOrder": row.sort_order,
        "status": row.status,
        "createdAt": row.created_at.strftime("%Y-%m-%d %H:%M:%S") if row.created_at else "",
    }


@router.get("")
def list_showcase(
    request: Request,
    placement: str | None = Query(default=None),
    productId: str | None = Query(default=None),
    mediaType: str | None = Query(default=None),
    includeOffline: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    q = db.query(MiniProgramShowcase)
    if not includeOffline:
        q = q.filter(MiniProgramShowcase.status == "已上架")
    if placement:
        q = q.filter(MiniProgramShowcase.placement == placement)
    if productId:
        q = q.filter(MiniProgramShowcase.product_id == productId)
    if mediaType:
        q = q.filter(MiniProgramShowcase.media_type == mediaType)
    rows = (
        q.order_by(MiniProgramShowcase.sort_order.desc(), MiniProgramShowcase.created_at.desc())
        .limit(limit)
        .all()
    )
    items = [_to_out(r) for r in rows]
    return ok({"items": items, "total": len(items)}, request)


@router.post("/publish")
def publish_to_miniprogram(
    payload: ShowcasePublishIn,
    request: Request,
    db: Session = Depends(get_db),
):
    """一键将 AI 生成的爆款海报图或爆款商业视频推送至微信小程序。"""
    media_type = payload.mediaType
    source_id = (payload.sourceId or "").strip()
    product_id = (payload.productId or "").strip()
    media_url = (payload.mediaUrl or "").strip()
    cover_url = (payload.coverUrl or "").strip()
    title = (payload.title or "").strip()
    product_title = ""

    # 若传了 sourceId，自动从海报资产表或视频任务表补全真实地址与关联商品
    if source_id and media_type == "poster":
        poster = db.get(PosterAsset, source_id)
        if poster:
            media_url = media_url or (poster.image_url or "")
            cover_url = cover_url or (poster.image_url or "")
            product_id = product_id or (poster.product_id or "")
            title = title or (poster.title or poster.role or "AI爆款海报")
    elif source_id and media_type == "video":
        vt = db.get(VideoTask, source_id)
        if vt:
            media_url = media_url or (storage.resolve_media_url(vt.output_path, "media") if vt.output_path else "")
            cover_url = cover_url or (vt.cover or "")
            title = title or (vt.product_title or "AI爆款短视频")
            if not product_id and vt.storyboard_id:
                sb = db.get(Storyboard, vt.storyboard_id)
                if sb:
                    product_id = sb.product_id or ""
                    product_title = sb.product_title or ""

    if not media_url:
        raise ApiError("缺少可发布的媒体地址 mediaUrl（请先完成海报/视频生成）", 40050, 400)

    product = db.get(Product, product_id) if product_id else None
    if product:
        product_title = product.title
        cover_url = cover_url or (product.image or "")
        title = title or f"{product.title[:24]} · 爆款{'视频' if media_type == 'video' else '海报'}"
    else:
        title = title or ("AI 爆款讲解视频" if media_type == "video" else "AI 爆款推广海报")

    if media_type == "poster" and not cover_url:
        cover_url = media_url

    placements = [p for p in (payload.placements or []) if p in VALID_PLACEMENTS]
    if not placements:
        placements = ["home_feed", "product_video" if media_type == "video" else "product_gallery"]

    published_items: list[dict] = []
    dedup_count = 0

    for pl in placements:
        # 幂等判重：同一 source_id（或 media_url）在同一挂载位只保留 1 条已上架记录
        existing_q = db.query(MiniProgramShowcase).filter(
            MiniProgramShowcase.placement == pl,
            MiniProgramShowcase.media_type == media_type,
        )
        if source_id:
            existing = existing_q.filter(MiniProgramShowcase.source_id == source_id).first()
        else:
            existing = existing_q.filter(MiniProgramShowcase.media_url == media_url).first()

        if existing:
            existing.title = title[:128]
            existing.media_url = media_url[:512]
            existing.cover_url = cover_url[:512]
            existing.product_id = product_id[:64]
            existing.product_title = product_title[:255]
            existing.sort_order = int(payload.sortOrder or 100)
            existing.status = "已上架"
            dedup_count += 1
            published_items.append(_to_out(existing))
        else:
            row = MiniProgramShowcase(
                id=f"sc-{uuid.uuid4().hex[:10]}",
                media_type=media_type,
                source_id=source_id[:64],
                product_id=product_id[:64],
                product_title=product_title[:255],
                title=title[:128],
                media_url=media_url[:512],
                cover_url=cover_url[:512],
                placement=pl,
                sort_order=int(payload.sortOrder or 100),
                status="已上架",
            )
            db.add(row)
            db.flush()
            published_items.append(_to_out(row))

    cover_updated = False
    if payload.setAsProductCover and media_type == "poster" and product:
        product.image = media_url[:512]
        cover_updated = True

    db.commit()
    return ok(
        {
            "published": published_items,
            "count": len(published_items),
            "deduplicated": dedup_count > 0,
            "productCoverUpdated": cover_updated,
            "message": f"已一键同步至小程序（{len(published_items)} 个展示位）",
        },
        request,
    )


@router.delete("/{item_id}")
def unpublish_showcase(item_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(MiniProgramShowcase, item_id)
    if not row:
        raise ApiError("橱窗记录不存在", 40450, 404)
    db.delete(row)
    db.commit()
    return ok({"deleted": item_id}, request)
