"""运营数据大盘：全部指标来自真实库表聚合，口径统一在此。"""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ok
from app.db import get_db
from app.models import ChatMessage, KnowledgeAsset, Order, Product, VideoTask

router = APIRouter(prefix="/dashboard", tags=["大盘"])

PAID_STATES = ("已付款", "已发货", "已完成")


@router.get("/overview")
def overview(request: Request, days: int = 7, db: Session = Depends(get_db)):
    gmv = (
        db.query(func.coalesce(func.sum(Order.amount), 0))
        .filter(Order.status.in_(PAID_STATES))
        .scalar()
        or 0
    )
    order_total = db.query(func.count(Order.id)).scalar() or 0
    paid_count = db.query(func.count(Order.id)).filter(Order.status.in_(PAID_STATES)).scalar() or 0
    product_total = db.query(func.count(Product.id)).scalar() or 0
    on_sale = db.query(func.count(Product.id)).filter(Product.status == "在售").scalar() or 0
    low_stock = db.query(func.count(Product.id)).filter(Product.stock < 20).scalar() or 0
    sales_total = db.query(func.coalesce(func.sum(Product.sales), 0)).scalar() or 0
    assets = db.query(func.count(KnowledgeAsset.id)).scalar() or 0
    indexed = (
        db.query(func.count(KnowledgeAsset.id)).filter(KnowledgeAsset.status == "已索引").scalar() or 0
    )
    videos_done = (
        db.query(func.count(VideoTask.id)).filter(VideoTask.status == "已完成").scalar() or 0
    )
    negative = (
        db.query(func.count(ChatMessage.id))
        .filter(ChatMessage.role == "user", ChatMessage.sentiment == "负向")
        .scalar()
        or 0
    )
    comments = (
        db.query(func.count(ChatMessage.id)).filter(ChatMessage.role == "user").scalar() or 0
    )

    # 近 N 天订单趋势（按天聚合，缺失日补 0）
    since = date.today() - timedelta(days=days - 1)
    rows = (
        db.query(func.date(Order.created_at), func.count(Order.id), func.coalesce(func.sum(Order.amount), 0))
        .filter(func.date(Order.created_at) >= since)
        .group_by(func.date(Order.created_at))
        .all()
    )
    trend_map = {str(r[0]): {"orders": r[1], "amount": float(r[2])} for r in rows}
    trend = []
    for i in range(days):
        d = str(since + timedelta(days=i))
        trend.append(
            {"date": d[5:], "orders": trend_map.get(d, {}).get("orders", 0),
             "amount": trend_map.get(d, {}).get("amount", 0.0)}
        )

    # 平台分布
    platform_rows = db.query(Product.platform, func.count(Product.id)).group_by(Product.platform).all()
    platform_dist = [{"name": r[0], "value": r[1]} for r in platform_rows]

    # 库存水位（Top 8）
    stock_rows = (
        db.query(Product.title, Product.stock)
        .order_by(Product.stock.desc())
        .limit(8)
        .all()
    )
    stock_bars = [{"name": r[0][:8], "value": r[1]} for r in stock_rows]

    # 舆情分布（按用户消息的情感标签）
    senti_rows = (
        db.query(ChatMessage.sentiment, func.count(ChatMessage.id))
        .filter(ChatMessage.role == "user")
        .group_by(ChatMessage.sentiment)
        .all()
    )
    senti_counts = {(r[0] or "中性"): r[1] for r in senti_rows}
    senti_total = sum(senti_counts.values()) or 1
    sentiment = {
        "positive": round(senti_counts.get("正向", 0) / senti_total * 100),
        "neutral": round(senti_counts.get("中性", 0) / senti_total * 100),
        "negative": round(senti_counts.get("负向", 0) / senti_total * 100),
    }

    return ok(
        {
            "kpi": {
                "gmv": round(float(gmv), 2),
                "orders": order_total,
                "paid": paid_count,
                "avgOrderValue": round(float(gmv) / paid_count, 2) if paid_count else 0,
                "products": product_total,
                "onSale": on_sale,
                "lowStock": low_stock,
                "salesTotal": int(sales_total),
                "knowledgeAssets": assets,
                "knowledgeIndexed": indexed,
                "videosDone": videos_done,
                "negativeRate": round(negative / comments, 3) if comments else 0,
            },
            "trend": trend,
            "platformDist": platform_dist,
            "stockBars": stock_bars,
            "sentiment": sentiment,
        },
        request,
    )
