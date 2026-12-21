"""系统信息：数据来源与存储位置。

存在的理由：数据到底存在哪、哪些是种子、哪些是真实录入，必须能在界面上看见，
而不是只在文档里说一句。这里全部按真实统计返回，不做估算。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.api.core import ok
from app.config import settings
from app.db import get_db
from app.models import (
    ChatMessage,
    KnowledgeAsset,
    KnowledgeChunk,
    Order,
    PosterAsset,
    Product,
    Storyboard,
    StoryboardShot,
    VideoTask,
)

router = APIRouter(prefix="/system", tags=["系统"])

TABLES = [
    (Product, "products", "商品主数据"),
    (KnowledgeAsset, "knowledge_assets", "爆款素材"),
    (KnowledgeChunk, "knowledge_chunks", "素材切片（对应 Milvus 向量）"),
    (PosterAsset, "poster_assets", "AI 海报图资产"),
    (Storyboard, "storyboards", "分镜剧本"),
    (StoryboardShot, "storyboard_shots", "分镜镜头"),
    (VideoTask, "video_tasks", "出片任务"),
    (Order, "orders", "订单"),
    (ChatMessage, "chat_messages", "客服会话"),
]


@router.get("/data-source")
def data_source(request: Request, db: Session = Depends(get_db)):
    tables = []
    total = 0
    for model, name, purpose in TABLES:
        rows = db.query(func.count(model.id)).scalar() or 0
        total += rows
        tables.append({"table": name, "rows": int(rows), "purpose": purpose})

    orders_by_channel = {
        r[0] or "未标注": int(r[1])
        for r in db.query(Order.channel, func.count(Order.id)).group_by(Order.channel).all()
    }
    products_by_source = {
        r[0] or "未标注": int(r[1])
        for r in db.query(Product.source, func.count(Product.id)).group_by(Product.source).all()
    }

    # Milvus 里的真实实体数（不是 MySQL 的切片数）
    milvus = {"collection": settings.MILVUS_COLLECTION, "entities": 0, "error": ""}
    try:
        from app.services import vectorstore

        client = vectorstore.client()
        # stats.row_count 会含已删除但未压实的记录，实际条数用 query 数更准
        rows = client.query(
            collection_name=settings.MILVUS_COLLECTION,
            filter="id >= 0",
            output_fields=["id"],
            limit=10000,
        )
        milvus["entities"] = len(rows)
    except Exception as exc:  # noqa: BLE001
        milvus["error"] = str(exc)[:150]

    media = sorted(settings.MEDIA_DIR.glob("*.mp4")) if settings.MEDIA_DIR.exists() else []
    uploads = (
        [p for p in settings.UPLOAD_DIR.iterdir() if p.is_file()]
        if settings.UPLOAD_DIR.exists()
        else []
    )

    return ok(
        {
            "storage": {
                "engine": "MySQL",
                "host": f"{settings.DB_HOST}:{settings.DB_PORT}",
                "database": settings.DB_NAME,
                "tables": tables,
                "totalRows": total,
            },
            "ordersByChannel": orders_by_channel,
            "productsBySource": products_by_source,
            "vectorStore": milvus,
            "files": {
                "mediaDir": str(settings.MEDIA_DIR),
                "mediaCount": len(media),
                "mediaBytes": sum(p.stat().st_size for p in media),
                "uploadDir": str(settings.UPLOAD_DIR),
                "uploadCount": len(uploads),
            },
            "seed": {
                "writtenBy": "server/app/bootstrap.py",
                "note": "首次启动时写入的演示数据；channel=种子 / source 标注来源，可逐条区分",
            },
        },
        request,
    )


@router.get("/db-tables")
def db_tables(request: Request, db: Session = Depends(get_db)):
    """直接读 information_schema，给出数据库层的真实表与行数（与 ORM 统计互相印证）。"""
    rows = db.execute(
        text(
            "SELECT table_name, table_rows FROM information_schema.tables "
            "WHERE table_schema = :db ORDER BY table_name"
        ),
        {"db": settings.DB_NAME},
    ).all()
    return ok([{"table": r[0], "rows": int(r[1] or 0)} for r in rows], request)
