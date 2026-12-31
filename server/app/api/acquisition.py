"""多平台自动获客中心 API：渠道管理、自动发布排期、单视频转化归因、公域评论线索与 Webhook 预留。"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import get_db
from app.models import (
    AcquisitionChannel,
    AcquisitionLead,
    AcquisitionPost,
    Product,
)
from app.services import acquisition as acq_svc

router = APIRouter(prefix="/acquisition", tags=["多平台自动获客"])


def _post_out(row: AcquisitionPost) -> dict:
    views = int(row.views or 0)
    leads = int(row.leads_count or 0)
    orders = int(row.orders_count or 0)
    lead_cvr = round((orders / leads) * 100, 1) if leads > 0 else 0.0
    view_cvr = round((orders / views) * 100, 2) if views > 0 else 0.0
    return {
        "id": row.id,
        "platform": row.platform,
        "platformName": acq_svc.PLATFORM_META.get(row.platform, {}).get("name", row.platform),
        "channelId": row.channel_id,
        "productId": row.product_id,
        "productTitle": row.product_title,
        "mediaType": row.media_type,
        "title": row.title,
        "caption": row.caption,
        "hashtags": row.hashtags,
        "pinnedComment": row.pinned_comment,
        "mediaUrl": row.media_url,
        "coverUrl": row.cover_url,
        "publishMode": row.publish_mode,
        "status": row.status,
        "scheduledAt": row.scheduled_at,
        "publishedAt": row.published_at,
        "externalPostUrl": row.external_post_url,
        "views": views,
        "likes": int(row.likes or 0),
        "commentsCount": int(row.comments_count or 0),
        "leadsCount": leads,
        "ordersCount": orders,
        "gmv": round(float(row.gmv or 0.0), 2),
        "leadConversionRate": lead_cvr,
        "viewConversionRate": view_cvr,
        "isDemo": bool(row.is_demo),
        "createdAt": row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else "",
    }


def _lead_out(row: AcquisitionLead) -> dict:
    return {
        "id": row.id,
        "platform": row.platform,
        "platformName": acq_svc.PLATFORM_META.get(row.platform, {}).get("name", row.platform),
        "postId": row.post_id,
        "postTitle": row.post_title,
        "productId": row.product_id,
        "productTitle": row.product_title,
        "customerName": row.customer_name,
        "customerHandle": row.customer_handle,
        "sourceType": row.source_type,
        "commentText": row.comment_text,
        "intentLevel": row.intent_level,
        "intentTags": [t for t in (row.intent_tags or "").split(",") if t],
        "aiReply": row.ai_reply,
        "replyStyle": row.reply_style,
        "replyStatus": row.reply_status,
        "orderAmount": round(float(row.order_amount or 0.0), 2),
        "isDemo": bool(row.is_demo),
        "createdAt": row.created_at.strftime("%Y-%m-%d %H:%M") if row.created_at else "",
    }


def _channel_out(row: AcquisitionChannel, posts: list[AcquisitionPost], leads: list[AcquisitionLead]) -> dict:
    c_posts = [p for p in posts if p.platform == row.platform]
    c_leads = [l for l in leads if l.platform == row.platform]
    views = sum(int(p.views or 0) for p in c_posts)
    leads_cnt = sum(int(p.leads_count or 0) for p in c_posts)
    orders_cnt = sum(int(p.orders_count or 0) for p in c_posts)
    gmv = round(sum(float(p.gmv or 0.0) for p in c_posts), 2)
    cvr = round((orders_cnt / leads_cnt) * 100, 1) if leads_cnt > 0 else 0.0
    pending_leads = sum(1 for l in c_leads if l.reply_status == "待回复")
    return {
        "id": row.id,
        "platform": row.platform,
        "name": row.name,
        "accountName": row.account_name,
        "accountId": row.account_id,
        "authMode": row.auth_mode,
        "webhookUrl": row.webhook_url,
        "autoPublishEnabled": bool(row.auto_publish_enabled),
        "autoReplyEnabled": bool(row.auto_reply_enabled),
        "status": row.status,
        "followers": int(row.followers or 0),
        "notes": row.notes,
        "stats": {
            "postsCount": len(c_posts),
            "publishedCount": sum(1 for p in c_posts if p.status == "已发布"),
            "scheduledCount": sum(1 for p in c_posts if p.status == "定时排期"),
            "views": views,
            "leadsCount": leads_cnt,
            "ordersCount": orders_cnt,
            "gmv": gmv,
            "conversionRate": cvr,
            "pendingLeads": pending_leads,
        },
    }


@router.get("/overview")
def get_overview(request: Request, db: Session = Depends(get_db)):
    acq_svc.ensure_demo_seed(db)
    channels = db.query(AcquisitionChannel).order_by(AcquisitionChannel.id.asc()).all()
    posts = db.query(AcquisitionPost).all()
    leads = db.query(AcquisitionLead).all()

    total_views = sum(int(p.views or 0) for p in posts)
    total_leads = sum(int(p.leads_count or 0) for p in posts)
    total_orders = sum(int(p.orders_count or 0) for p in posts)
    total_gmv = round(sum(float(p.gmv or 0.0) for p in posts), 2)
    avg_cvr = round((total_orders / total_leads) * 100, 1) if total_leads > 0 else 0.0
    pending_replies = sum(1 for l in leads if l.reply_status == "待回复")

    return ok(
        {
            "summary": {
                "totalPosts": len(posts),
                "publishedPosts": sum(1 for p in posts if p.status == "已发布"),
                "scheduledPosts": sum(1 for p in posts if p.status == "定时排期"),
                "totalViews": total_views,
                "totalLeads": total_leads,
                "totalOrders": total_orders,
                "totalGmv": total_gmv,
                "conversionRate": avg_cvr,
                "pendingReplies": pending_replies,
                "previewMode": True,
            },
            "channels": [_channel_out(c, posts, leads) for c in channels],
        },
        request,
    )


class ChannelUpdateIn(BaseModel):
    accountName: str | None = None
    authMode: Literal["preview_sim", "webhook", "official_api"] | None = None
    webhookUrl: str | None = None
    autoPublishEnabled: bool | None = None
    autoReplyEnabled: bool | None = None
    notes: str | None = None


@router.put("/channels/{channel_id}")
def update_channel(
    channel_id: str,
    payload: ChannelUpdateIn,
    request: Request,
    db: Session = Depends(get_db),
):
    acq_svc.ensure_demo_seed(db)
    row = db.get(AcquisitionChannel, channel_id)
    if not row:
        raise ApiError("未找到该获客渠道", 40461, 404)
    if payload.accountName is not None:
        row.account_name = payload.accountName.strip()[:128]
    if payload.authMode is not None:
        row.auth_mode = payload.authMode
        row.status = {
            "preview_sim": "已连接",
            "webhook": "已连接(Webhook)" if (payload.webhookUrl or row.webhook_url) else "Webhook 待接入",
            "official_api": "官方API 待授权",
        }.get(payload.authMode, row.status)
    if payload.webhookUrl is not None:
        row.webhook_url = payload.webhookUrl.strip()[:512]
        if row.auth_mode == "webhook":
            row.status = "已连接(Webhook)" if row.webhook_url else "Webhook 待接入"
    if payload.autoPublishEnabled is not None:
        row.auto_publish_enabled = payload.autoPublishEnabled
    if payload.autoReplyEnabled is not None:
        row.auto_reply_enabled = payload.autoReplyEnabled
    if payload.notes is not None:
        row.notes = payload.notes.strip()[:255]
    db.commit()
    posts = db.query(AcquisitionPost).all()
    leads = db.query(AcquisitionLead).all()
    return ok(_channel_out(row, posts, leads), request)


@router.get("/posts")
def list_posts(
    request: Request,
    platform: str | None = Query(default=None),
    status: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    acq_svc.ensure_demo_seed(db)
    q = db.query(AcquisitionPost)
    if platform and platform != "all":
        q = q.filter(AcquisitionPost.platform == platform)
    if status and status != "all":
        q = q.filter(AcquisitionPost.status == status)
    rows = q.order_by(AcquisitionPost.created_at.desc(), AcquisitionPost.id.desc()).all()
    return ok({"items": [_post_out(r) for r in rows], "total": len(rows)}, request)


class CreatePostIn(BaseModel):
    platforms: list[str] = Field(default_factory=lambda: ["douyin"])
    productId: str = ""
    productTitle: str = ""
    mediaType: Literal["video", "poster", "article"] = "video"
    title: str
    caption: str = ""
    hashtags: str = ""
    pinnedComment: str = ""
    mediaUrl: str = ""
    coverUrl: str = ""
    publishMode: Literal["instant", "auto_schedule", "webhook"] = "instant"
    scheduledAt: str = ""


@router.post("/posts")
def create_posts(payload: CreatePostIn, request: Request, db: Session = Depends(get_db)):
    acq_svc.ensure_demo_seed(db)
    title = (payload.title or "").strip()
    if not title:
        raise ApiError("请填写发布标题", 40061, 400)

    compliance = acq_svc.check_ad_compliance(f"{title}\n{payload.caption}\n{payload.pinnedComment}")
    product = db.get(Product, payload.productId) if payload.productId else None
    product_title = payload.productTitle or (product.title if product else "精选爆款商品")
    media_url = (payload.mediaUrl or "").strip() or "/media/flow-video-p-002.mp4"
    cover_url = (payload.coverUrl or "").strip() or (
        product.image if product and product.image else "/uploads/flow-poster-p-002-p1.jpg"
    )

    valid_platforms = [p for p in (payload.platforms or []) if p in acq_svc.PLATFORM_META]
    if not valid_platforms:
        valid_platforms = ["douyin"]

    created_items: list[dict] = []
    dispatches: list[dict] = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    for plat in valid_platforms:
        channel = db.query(AcquisitionChannel).filter(AcquisitionChannel.platform == plat).first()
        post_id = f"acq-{plat[:3]}-{uuid.uuid4().hex[:6]}"
        is_scheduled = payload.publishMode == "auto_schedule" and bool(payload.scheduledAt.strip())

        row = AcquisitionPost(
            id=post_id,
            platform=plat,
            channel_id=channel.id if channel else "",
            product_id=payload.productId[:64],
            product_title=product_title[:255],
            media_type=payload.mediaType,
            title=title[:255],
            caption=payload.caption,
            hashtags=payload.hashtags[:255],
            pinned_comment=payload.pinnedComment[:512],
            media_url=media_url[:512],
            cover_url=cover_url[:512],
            publish_mode=payload.publishMode,
            status="定时排期" if is_scheduled else "已发布",
            scheduled_at=payload.scheduledAt.strip() if is_scheduled else now_str,
            published_at="" if is_scheduled else now_str,
            external_post_url="",
            views=0,
            likes=0,
            comments_count=0,
            leads_count=0,
            orders_count=0,
            gmv=0.0,
            is_demo=False,
        )
        db.add(row)
        db.flush()

        if not is_scheduled and channel:
            disp = acq_svc.dispatch_publish_adapter(channel, row)
            row.external_post_url = disp["externalUrl"]
            dispatches.append({"platform": plat, **disp})
            # 预览模式立即模拟首批曝光与线索，方便前端直观看到获客效果
            acq_svc.simulate_post_growth(db, row)
        else:
            db.commit()

        created_items.append(_post_out(row))

    return ok(
        {
            "items": created_items,
            "count": len(created_items),
            "dispatches": dispatches,
            "compliance": compliance,
        },
        request,
    )


@router.post("/posts/{post_id}/publish-now")
def publish_post_now(post_id: str, request: Request, db: Session = Depends(get_db)):
    acq_svc.ensure_demo_seed(db)
    row = db.get(AcquisitionPost, post_id)
    if not row:
        raise ApiError("未找到该发布任务", 40462, 404)
    channel = db.query(AcquisitionChannel).filter(AcquisitionChannel.platform == row.platform).first()
    row.status = "已发布"
    row.published_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    disp = acq_svc.dispatch_publish_adapter(channel, row) if channel else {"externalUrl": "", "message": "已发布"}
    row.external_post_url = disp.get("externalUrl", "")
    growth = acq_svc.simulate_post_growth(db, row)
    return ok({"post": _post_out(row), "dispatch": disp, "growth": growth}, request)


@router.post("/posts/{post_id}/simulate-traffic")
def simulate_traffic(post_id: str, request: Request, db: Session = Depends(get_db)):
    acq_svc.ensure_demo_seed(db)
    row = db.get(AcquisitionPost, post_id)
    if not row:
        raise ApiError("未找到该发布任务", 40462, 404)
    growth = acq_svc.simulate_post_growth(db, row)
    return ok({"post": _post_out(row), "growth": growth}, request)


@router.delete("/posts/{post_id}")
def delete_post(post_id: str, request: Request, db: Session = Depends(get_db)):
    row = db.get(AcquisitionPost, post_id)
    if not row:
        raise ApiError("未找到该发布任务", 40462, 404)
    db.delete(row)
    db.commit()
    return ok({"deleted": post_id}, request)


@router.get("/leads")
def list_leads(
    request: Request,
    platform: str | None = Query(default=None),
    intentLevel: str | None = Query(default=None),
    replyStatus: str | None = Query(default=None),
    postId: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    acq_svc.ensure_demo_seed(db)
    q = db.query(AcquisitionLead)
    if platform and platform != "all":
        q = q.filter(AcquisitionLead.platform == platform)
    if intentLevel and intentLevel != "all":
        q = q.filter(AcquisitionLead.intent_level == intentLevel)
    if replyStatus and replyStatus != "all":
        q = q.filter(AcquisitionLead.reply_status == replyStatus)
    if postId:
        q = q.filter(AcquisitionLead.post_id == postId)
    rows = q.order_by(AcquisitionLead.created_at.desc(), AcquisitionLead.id.desc()).limit(200).all()
    return ok({"items": [_lead_out(r) for r in rows], "total": len(rows)}, request)


class ImportLeadsIn(BaseModel):
    platform: str = "douyin"
    postId: str = ""
    productId: str = ""
    sourceType: str = "外部导入"
    rawText: str
    autoGenerateReply: bool = True


@router.post("/leads/import")
def import_leads(payload: ImportLeadsIn, request: Request, db: Session = Depends(get_db)):
    """批量粘贴导入各平台客户评论（每行一条，支持 `昵称: 评论内容` 或纯评论文本）。"""
    acq_svc.ensure_demo_seed(db)
    lines = [ln.strip() for ln in (payload.rawText or "").splitlines() if ln.strip()]
    if not lines:
        raise ApiError("请至少输入一条客户评论内容", 40063, 400)

    plat = payload.platform if payload.platform in acq_svc.PLATFORM_META else "douyin"
    post = db.get(AcquisitionPost, payload.postId) if payload.postId else None
    product_id = payload.productId or (post.product_id if post else "")
    product = db.get(Product, product_id) if product_id else None
    product_title = (product.title if product else "") or (post.product_title if post else "精选爆款商品")
    unit_price = float(product.price) if product and product.price else 69.0

    created: list[dict] = []
    for idx, line in enumerate(lines[:50], start=1):
        if "：" in line:
            cname, ctext = line.split("：", 1)
        elif ":" in line:
            cname, ctext = line.split(":", 1)
        else:
            cname, ctext = f"公域访客{idx}", line
        cname = cname.strip()[:48] or f"公域访客{idx}"
        ctext = ctext.strip()
        if not ctext:
            continue
        level, tags = acq_svc.detect_intent(ctext)
        ai_reply = ""
        reply_status = "待回复"
        if payload.autoGenerateReply:
            gen = acq_svc.generate_ai_reply(
                platform=plat,
                comment_text=ctext,
                product_title=product_title,
                price=unit_price,
                style="安全引流" if plat == "xiaohongshu" else "种草解答",
                intent_tags=tags,
            )
            ai_reply = gen["reply"]
        row = AcquisitionLead(
            id=f"lead-{uuid.uuid4().hex[:8]}",
            platform=plat,
            post_id=post.id if post else "",
            post_title=post.title if post else "",
            product_id=product_id[:64],
            product_title=product_title[:255],
            customer_name=cname,
            customer_handle=f"imp_{uuid.uuid4().hex[:5]}",
            source_type=payload.sourceType[:24],
            comment_text=ctext,
            intent_level=level,
            intent_tags=",".join(tags),
            ai_reply=ai_reply,
            reply_style="安全引流" if plat == "xiaohongshu" else "种草解答",
            reply_status=reply_status,
            order_amount=0.0,
            is_demo=False,
        )
        db.add(row)
        db.flush()
        created.append(_lead_out(row))

    if post:
        post.comments_count = int(post.comments_count or 0) + len(created)
        post.leads_count = int(post.leads_count or 0) + len(created)

    db.commit()
    return ok({"items": created, "imported": len(created)}, request)


class GenerateReplyIn(BaseModel):
    style: Literal["种草解答", "促单逼单", "安全引流"] = "种草解答"
    markSent: bool = False


@router.post("/leads/{lead_id}/ai-reply")
def ai_reply_lead(
    lead_id: str,
    payload: GenerateReplyIn,
    request: Request,
    db: Session = Depends(get_db),
):
    acq_svc.ensure_demo_seed(db)
    row = db.get(AcquisitionLead, lead_id)
    if not row:
        raise ApiError("未找到该客户线索", 40463, 404)
    product = db.get(Product, row.product_id) if row.product_id else None
    unit_price = float(product.price) if product and product.price else 69.0
    tags = [t for t in (row.intent_tags or "").split(",") if t]
    gen = acq_svc.generate_ai_reply(
        platform=row.platform,
        comment_text=row.comment_text,
        product_title=row.product_title,
        price=unit_price,
        style=payload.style,
        intent_tags=tags,
    )
    row.ai_reply = gen["reply"]
    row.reply_style = payload.style
    if payload.markSent:
        row.reply_status = "AI已自动回复"
    db.commit()
    return ok({"lead": _lead_out(row), "generation": gen}, request)


class UpdateLeadStatusIn(BaseModel):
    replyStatus: Literal["待回复", "AI已自动回复", "人工已回复", "已转下单"]
    aiReply: str | None = None
    orderAmount: float | None = None


@router.patch("/leads/{lead_id}/status")
def update_lead_status(
    lead_id: str,
    payload: UpdateLeadStatusIn,
    request: Request,
    db: Session = Depends(get_db),
):
    acq_svc.ensure_demo_seed(db)
    row = db.get(AcquisitionLead, lead_id)
    if not row:
        raise ApiError("未找到该客户线索", 40463, 404)

    prev_status = row.reply_status
    row.reply_status = payload.replyStatus
    if payload.aiReply is not None:
        row.ai_reply = payload.aiReply.strip()

    if payload.replyStatus == "已转下单":
        product = db.get(Product, row.product_id) if row.product_id else None
        amt = float(payload.orderAmount) if payload.orderAmount and payload.orderAmount > 0 else (
            float(product.price) if product and product.price else 69.0
        )
        row.order_amount = round(amt, 2)
        if prev_status != "已转下单" and row.post_id:
            post = db.get(AcquisitionPost, row.post_id)
            if post:
                post.orders_count = int(post.orders_count or 0) + 1
                post.gmv = round(float(post.gmv or 0.0) + amt, 2)

    db.commit()
    return ok(_lead_out(row), request)


class InboundWebhookIn(BaseModel):
    """预留外部平台 / Dify / 第三方客服网关消息回调契约。"""

    platform: str = "douyin"
    postId: str = ""
    productId: str = ""
    customerName: str = "公域访客"
    customerHandle: str = ""
    sourceType: str = "私信咨询"
    commentText: str


@router.post("/inbound-webhook")
def inbound_webhook(payload: InboundWebhookIn, request: Request, db: Session = Depends(get_db)):
    """标准外部获客消息接入接口：接收评论/私信 → 意向识别 → 自动生成合规回复并返回。"""
    acq_svc.ensure_demo_seed(db)
    text = (payload.commentText or "").strip()
    if not text:
        raise ApiError("commentText 不能为空", 40064, 400)
    plat = payload.platform if payload.platform in acq_svc.PLATFORM_META else "douyin"
    channel = db.query(AcquisitionChannel).filter(AcquisitionChannel.platform == plat).first()
    post = db.get(AcquisitionPost, payload.postId) if payload.postId else None
    product_id = payload.productId or (post.product_id if post else "")
    product = db.get(Product, product_id) if product_id else None
    product_title = (product.title if product else "") or (post.product_title if post else "精选爆款商品")
    unit_price = float(product.price) if product and product.price else 69.0

    level, tags = acq_svc.detect_intent(text)
    style = "安全引流" if plat == "xiaohongshu" else "种草解答"
    gen = acq_svc.generate_ai_reply(
        platform=plat,
        comment_text=text,
        product_title=product_title,
        price=unit_price,
        style=style,
        intent_tags=tags,
    )
    auto_sent = bool(channel and channel.auto_reply_enabled)

    row = AcquisitionLead(
        id=f"lead-{uuid.uuid4().hex[:8]}",
        platform=plat,
        post_id=post.id if post else "",
        post_title=post.title if post else "",
        product_id=product_id[:64],
        product_title=product_title[:255],
        customer_name=(payload.customerName or "公域访客")[:64],
        customer_handle=(payload.customerHandle or f"wh_{uuid.uuid4().hex[:5]}")[:64],
        source_type=(payload.sourceType or "私信咨询")[:24],
        comment_text=text,
        intent_level=level,
        intent_tags=",".join(tags),
        ai_reply=gen["reply"],
        reply_style=style,
        reply_status="AI已自动回复" if auto_sent else "待回复",
        order_amount=0.0,
        is_demo=False,
    )
    db.add(row)
    if post:
        post.comments_count = int(post.comments_count or 0) + 1
        post.leads_count = int(post.leads_count or 0) + 1
    db.commit()

    return ok(
        {
            "lead": _lead_out(row),
            "suggestedReply": gen["reply"],
            "autoReplied": auto_sent,
        },
        request,
    )


@router.post("/reset-demo")
def reset_demo(request: Request, db: Session = Depends(get_db)):
    counts = acq_svc.ensure_demo_seed(db, force_reset=True)
    return ok({"reset": True, **counts}, request)
