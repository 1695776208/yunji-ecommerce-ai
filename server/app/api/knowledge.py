"""爆款知识库：入库 → 切分 → bge-m3 向量化 → Milvus；检索测试台。"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok, page
from app.db import SessionLocal, get_db
from app.models import KnowledgeAsset
from app.schemas import KnowledgeAssetCreate, KnowledgeAssetOut, RagHitOut, RagSearchIn
from app.services import asset_score, rag, semantic_cache, text_quality, vectorstore

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/knowledge", tags=["知识库"])


def _index_task(asset_id: str) -> None:
    """后台索引：独立会话，避免请求结束会话被关。"""
    db = SessionLocal()
    try:
        asset = db.get(KnowledgeAsset, asset_id)
        if not asset:
            return
        rag.index_asset(db, asset)
    except Exception as exc:
        logger.exception("background index failed: %s", exc)
    finally:
        db.close()


@router.get("/assets")
def list_assets(
    request: Request,
    platform: str | None = None,
    status: str | None = None,
    page_no: int = Query(1, alias="page", ge=1),
    size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    q = db.query(KnowledgeAsset)
    if platform:
        q = q.filter(KnowledgeAsset.platform == platform)
    if status:
        q = q.filter(KnowledgeAsset.status == status)
    total = q.count()
    rows = q.order_by(KnowledgeAsset.created_at.desc()).offset((page_no - 1) * size).limit(size).all()
    items = []
    for r in rows:
        d = KnowledgeAssetOut.model_validate(r).model_dump()
        d["indexedAt"] = r.indexed_at
        items.append(d)
    return ok(page(items, total, page_no, size), request)


@router.post("/assets")
def create_asset(
    payload: KnowledgeAssetCreate,
    request: Request,
    tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # 先判断这段文字里有没有真正的正文：小红书分享出来的是「标题 + 口令 + 链接」，
    # 直接入库会得到一条状态「已索引」却永远检索不到的空壳素材。
    usable, reason, cleaned = text_quality.assess(payload.content)
    if not usable:
        raise ApiError(reason, 40042, 400)

    title = (payload.title or "").strip() or cleaned[:24]
    # 热度分是「这条素材本身的内容质量参考」（0–10），不参与检索排序。
    # 用户没填（0）时按正文自动估：否则从链接入库的素材永远是 0 分，
    # 和种子里人工标的 8.x 排在一起，看起来像数据坏了。
    score = payload.score if payload.score > 0 else asset_score.estimate(cleaned, title)

    asset = KnowledgeAsset(
        id=f"k-{uuid.uuid4().hex[:10]}",
        title=title,
        platform=payload.platform,
        format=payload.format,
        industry=payload.industry,
        score=score,
        content=cleaned,
        tags=json.dumps(payload.tags, ensure_ascii=False),
        status="未索引",
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    if payload.content.strip():
        tasks.add_task(_index_task, asset.id)
        asset.status = "索引中"
        db.commit()
    d = KnowledgeAssetOut.model_validate(asset).model_dump()
    d["tags"] = payload.tags
    return ok(d, request)


@router.post("/assets/{asset_id}/index")
def reindex_asset(
    asset_id: str, request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db)
):
    asset = db.get(KnowledgeAsset, asset_id)
    if not asset:
        raise ApiError("素材不存在", 40402, 404)
    # 顺手补一次估分：早期从链接入库的素材 score 是 0（从没算过），
    # 重建索引时把它修好，不必再单独跑修数据脚本。
    if (asset.score or 0) <= 0:
        asset.score = asset_score.estimate(asset.content or "", asset.title or "")
    asset.status = "索引中"
    asset.error_msg = ""
    db.commit()
    tasks.add_task(_index_task, asset_id)
    return ok({"id": asset_id, "status": "索引中"}, request)


@router.delete("/assets/{asset_id}")
def delete_asset(asset_id: str, request: Request, db: Session = Depends(get_db)):
    asset = db.get(KnowledgeAsset, asset_id)
    if not asset:
        raise ApiError("素材不存在", 40402, 404)
    # 顺序必须是「先删向量，后删记录」，且向量删不掉就不能往下走：
    # 记录一旦删了而向量还在，这条向量就再也没有入口能清掉（检索还会命中它），
    # 属于不可恢复的脏数据；宁可让用户重试，也不留孤儿。
    try:
        rag.vectorstore.delete_by_asset(asset_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("milvus delete failed, abort deletion: %s", exc)
        raise ApiError(
            "向量服务暂时不可用，素材未删除（避免留下无法清理的残留向量）。"
            "请确认 Docker 容器 eshop_milvus 已启动后重试。",
            50310,
            503,
        )
    db.delete(asset)
    db.commit()
    semantic_cache.invalidate()
    return ok({"deleted": asset_id}, request)


@router.post("/cleanup")
def cleanup_orphans(request: Request, db: Session = Depends(get_db)):
    """清理孤儿向量：素材已从库里删掉，但向量还留着。

    历史版本删除素材时如果向量库没响应，就会产生这种残留——它检索得到却删不掉
    （界面上已经没有这条素材了）。这里按「向量里的 asset_id 在库里是否还存在」比对清理。
    """
    alive = {row[0] for row in db.query(KnowledgeAsset.id).all()}
    try:
        removed = vectorstore.delete_orphans(alive)
    except Exception as exc:  # noqa: BLE001
        logger.warning("orphan cleanup failed: %s", exc)
        raise ApiError(
            "向量服务暂时不可用，无法检查残留向量。请确认 Milvus 已启动后重试。", 50311, 503
        )
    return ok({"removed": removed, "remaining": vectorstore.count()}, request)


@router.post("/search")
def search(payload: RagSearchIn, request: Request, db: Session = Depends(get_db)):
    if not payload.query.strip():
        raise ApiError("检索词不能为空")
    hits = rag.search(
        db, payload.query, top_k=payload.topK, platform=payload.platform, fmt=payload.format
    )
    out = [
        RagHitOut(
            assetId=h["asset_id"],
            title=h["title"],
            excerpt=h["text"][:220],
            score=h["score"],
            vectorScore=h.get("vectorScore", h["score"]),
            platform=h["platform"],
        ).model_dump()
        for h in hits
    ]
    # 检索接口保持「数组」契约不变（前端直接 map）；向量库不可用时给 503 + 可执行提示，
    # 而不是静默返回空数组（会让人误以为素材没入库）或者 500（整页报错）。
    if not hits and vectorstore.last_error:
        raise ApiError(
            "知识库暂时连不上：向量服务（Milvus）未启动或正在重启。"
            "启动 Docker（容器 eshop_milvus）后重试。",
            50003,
            503,
        )
    return ok(out, request)


@router.get("/stats")
def stats(request: Request, db: Session = Depends(get_db)):
    base = rag.stats()
    base["assets"] = db.query(func.count(KnowledgeAsset.id)).scalar() or 0
    base["indexed"] = (
        db.query(func.count(KnowledgeAsset.id)).filter(KnowledgeAsset.status == "已索引").scalar() or 0
    )
    base["failed"] = (
        db.query(func.count(KnowledgeAsset.id)).filter(KnowledgeAsset.status == "失败").scalar() or 0
    )
    # 残留向量（素材已删、向量还在）不会在界面上显示，但检索仍可能命中它，
    # 所以这里如实报数，页面给出「清理」入口。向量库不可用时不算，避免把降级当异常。
    base["orphanCount"] = 0
    if not base.get("degraded"):
        try:
            alive = {row[0] for row in db.query(KnowledgeAsset.id).all()}
            base["orphanCount"] = len(vectorstore.find_orphans(alive))
        except Exception as exc:  # noqa: BLE001
            logger.debug("orphan scan skipped: %s", exc)
    return ok(base, request)
