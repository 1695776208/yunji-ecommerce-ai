"""RAG：结构化切分 → bge-m3 向量化 → Milvus 入库 → 混合检索（向量 + 关键词重排）。

设计对齐 PRD M3：按平台/体裁元数据过滤下推到 Milvus，不在应用层全量过滤。
"""
from __future__ import annotations

import json
import logging
import re
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import KnowledgeAsset, KnowledgeChunk
from app.services import embedding, reranker, semantic_cache, vectorstore

logger = logging.getLogger(__name__)

CHUNK_SIZE = 420
CHUNK_OVERLAP = 80

# —— 检索门槛（实测标定，非拍脑袋）——
# 用 6 条素材实测原始余弦分：命中 0.61–0.77，噪声 0.29–0.52。
# 所以 0.55 能干净切开「该召回」与「不该召回」；同时叠一个相对落差门槛，
# 防止某次全库分都偏高时把无关条目带进来。
MIN_VECTOR_SCORE = 0.55   # 绝对下限：低于此分一律视为不相关，返回空
REL_GAP = 0.78            # 相对下限：低于首条分数的 78% 也丢掉
VECTOR_WEIGHT = 0.72      # 向量分权重
KEYWORD_WEIGHT = 0.28     # 关键词分权重


def _bigrams(text: str) -> set[str]:
    """中文按二元组切，比单字集合 discriminative 得多。

    单字集合会把「保温杯」和「露营椅」共用的「的/一/不」算成相关，
    二元组只在真正连续出现的词上命中。
    """
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]", "", text or "")
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def keyword_score(query: str, text: str) -> float:
    """查询二元组在正文中的覆盖率，0–1。"""
    q = _bigrams(query)
    if not q:
        return 0.0
    return round(len(q & _bigrams(text)) / len(q), 4)


def split_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """中文友好切分：先按句末标点切句，再按长度聚合，带重叠。"""
    text = (text or "").strip()
    if not text:
        return []
    sentences = re.split(r"(?<=[。！？!?；;\n])", text)
    sentences = [s.strip() for s in sentences if s.strip()]
    chunks: list[str] = []
    buf = ""
    for sent in sentences:
        if len(buf) + len(sent) <= size:
            buf += sent
        else:
            if buf:
                chunks.append(buf)
            # 超长单句硬切
            while len(sent) > size:
                chunks.append(sent[:size])
                sent = sent[size - overlap :]
            buf = sent
    if buf:
        chunks.append(buf)
    # 加重叠：把上一块尾部拼到下一块头部，保证跨块语义不断裂
    if overlap > 0 and len(chunks) > 1:
        merged = [chunks[0]]
        for i in range(1, len(chunks)):
            tail = chunks[i - 1][-overlap:]
            merged.append((tail + chunks[i])[: size + overlap])
        chunks = merged
    return chunks


def index_asset(db: Session, asset: KnowledgeAsset) -> int:
    """全量重建单个素材的索引。返回 chunk 数。

    索引是后台任务，跑的过程中素材可能已被用户删除（入库后立刻删除就会这样）。
    此时不能把 ObjectDeletedError 抛进日志：素材都没了，索引结果本来就没有归宿，
    一屏堆栈只会掩盖真正的问题。但必须把刚写进向量库的向量删掉，
    否则会留下检索不到、也删不掉的孤儿向量。
    """
    asset_id = asset.id
    # 立刻把要用的字段全读出来：后面这个 ORM 对象可能被别的会话删掉，
    # 再访问属性会抛 ObjectDeletedError（入库后立刻删除就会这样）。
    content = asset.content
    title = asset.title
    platform = asset.platform
    fmt = asset.format
    industry = asset.industry or ""
    # 状态一律用 UPDATE 写，不给可能已失效的对象赋值
    db.execute(
        update(KnowledgeAsset).where(KnowledgeAsset.id == asset_id).values(status="索引中")
    )
    db.commit()

    try:
        vectorstore.delete_by_asset(asset_id)
        db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.asset_id == asset_id))
        db.commit()

        pieces = split_text(content)
        if not pieces:
            db.execute(
                update(KnowledgeAsset)
                .where(KnowledgeAsset.id == asset_id)
                .values(status="失败", error_msg="正文为空，无法切分")
            )
            db.commit()
            return 0

        vectors = embedding.encode(pieces)
        base = int(uuid.uuid4().int % 10_000_000_000) * 100
        rows: list[dict] = []
        for i, (piece, vec) in enumerate(zip(pieces, vectors)):
            milvus_id = base + i
            rows.append(
                {
                    "id": milvus_id,
                    "vector": vec,
                    "asset_id": asset_id,
                    "title": title,
                    "text": piece,
                    "platform": platform,
                    "format": fmt,
                    "industry": industry,
                }
            )
            db.add(
                KnowledgeChunk(
                    id=f"{asset_id}-{i}",
                    asset_id=asset_id,
                    seq=i,
                    text=piece,
                    milvus_id=milvus_id,
                )
            )
        # 向量化是最耗时的一步，素材很可能在这期间被删除。
        # 写入前再确认一次：否则会写入一批检索不到、也删不掉的孤儿向量。
        if not db.execute(
            select(KnowledgeAsset.id).where(KnowledgeAsset.id == asset_id)
        ).first():
            logger.info("索引任务作废：素材 %s 在向量化期间被删除", asset_id)
            return 0

        vectorstore.upsert(rows)
        from datetime import datetime

        db.execute(
            update(KnowledgeAsset)
            .where(KnowledgeAsset.id == asset_id)
            .values(
                status="已索引",
                chunks_count=len(pieces),
                error_msg="",
                indexed_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
        )
        db.commit()
        semantic_cache.invalidate()
        logger.info("indexed asset=%s chunks=%s", asset_id, len(pieces))
        return len(pieces)
    except Exception as exc:
        db.rollback()
        # 用 SELECT 单列确认素材是否还在：它会真查库，不像 db.get 会命中原会话缓存，
        # 从而避免拿着一个已被别的会话删除的对象继续写状态。
        still_there = db.execute(
            select(KnowledgeAsset.id).where(KnowledgeAsset.id == asset_id)
        ).first()
        if not still_there:
            try:
                vectorstore.delete_by_asset(asset_id)
            except Exception:  # noqa: BLE001  向量库可能同时不可用，清不掉就留给下次重建
                logger.warning("素材 %s 已删除，但其残留向量未能清理", asset_id)
            logger.info("索引任务作废：素材 %s 已被删除", asset_id)
            return 0
        db.execute(
            update(KnowledgeAsset)
            .where(KnowledgeAsset.id == asset_id)
            .values(status="失败", error_msg=str(exc)[:500])
        )
        db.commit()
        logger.exception("index_asset failed: %s", exc)
        raise


def search(
    db: Session,
    query: str,
    top_k: int = 5,
    platform: str | None = None,
    fmt: str | None = None,
    min_score: float = MIN_VECTOR_SCORE,
) -> list[dict]:
    """混合检索：向量召回 → 关键词重排 → 两级门槛过滤。

    返回空列表是正常结果：说明知识库里没有与该问题相关的内容，
    调用方应据此走「查数据库」或「转人工」，而不是拿低分条目硬答。

    向量库不可用时同样返回空列表，但 `vectorstore.last_error` 会被置上原文——
    调用方必须先看它，再决定说「没找到」还是「知识库连不上」。
    """
    try:
        vector = embedding.encode_one(query)
        hits = vectorstore.search(
            vector, top_k=max(top_k * 4, 12), platform=platform, fmt=fmt
        )
        # 成功即清标记：不能依赖下层顺手清掉，否则旧错误会一直挂成「不可用」
        vectorstore.last_error = ""
    except Exception as exc:  # noqa: BLE001  Embedding / Milvus 均为外部依赖，余额不足或超时绝不能把接口打成 500
        vectorstore.last_error = str(exc)[:200]
        logger.warning("向量检索不可用（已降级为空结果）：%s", exc)
        vectorstore.reset()
        return []
    if not hits:
        return []

    q_bi = _bigrams(query)
    for h in hits:
        kw = len(q_bi & _bigrams(h["text"])) / max(len(q_bi), 1) if q_bi else 0.0
        h["vectorScore"] = round(h["score"], 4)   # 原始余弦分，门槛只认它
        h["keywordScore"] = round(kw, 4)
        h["score"] = round(
            h["score"] * VECTOR_WEIGHT + kw * KEYWORD_WEIGHT, 4
        )

    # 两级门槛：绝对下限 + 相对落差
    top_vector = max(h["vectorScore"] for h in hits)
    cutoff = max(min_score, top_vector * REL_GAP)
    kept = [h for h in hits if h["vectorScore"] >= cutoff]
    kept.sort(key=lambda x: x["score"], reverse=True)
    # 若开启 Cross-Encoder 精排，保留更宽候选集交由 reranker 精排再截断 top_k
    candidate_cap = max(top_k * 2, 6) if reranker.status()["enabled"] else top_k
    kept = kept[:candidate_cap]

    # 回填素材真实标题（防止素材改名后 Milvus 里是旧值）
    asset_ids = [h["asset_id"] for h in kept]
    if asset_ids:
        rows = (
            db.query(KnowledgeAsset.id, KnowledgeAsset.title, KnowledgeAsset.platform)
            .filter(KnowledgeAsset.id.in_(asset_ids))
            .all()
        )
        title_map = {r.id: r.title for r in rows}
        for h in kept:
            h["title"] = title_map.get(h["asset_id"], h["title"])
    kept = reranker.rerank(query, kept, top_k=top_k)
    logger.info(
        "rag search q=%r raw=%s kept=%s", query[:20], len(hits), [h["vectorScore"] for h in kept]
    )
    return kept


def build_context(hits: list[dict], limit: int = 4) -> str:
    parts = []
    for i, h in enumerate(hits[:limit], 1):
        parts.append(f"[{i}] {h['title']}：{h['text']}")
    return "\n".join(parts)


def stats() -> dict:
    """知识库规模。向量库不可用时降级返回 0 + degraded 标记，而不是抛错。"""
    ok, err = vectorstore.available()
    if not ok:
        logger.warning("knowledge stats degraded: %s", err)
        return {
            "vector_count": 0,
            "collection": vectorstore.COLLECTION,
            "degraded": True,
            "error": "向量库未连接（Milvus 可能未启动）：" + err,
        }
    return {
        "vector_count": vectorstore.count(),
        "collection": vectorstore.COLLECTION,
        "degraded": False,
        "error": "",
    }
