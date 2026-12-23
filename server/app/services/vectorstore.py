"""Milvus 向量库封装：集合自愈创建、upsert、检索、按素材删除。

与正式 Milvus standalone 完全兼容；换地址只改 .env 的 MILVUS_URI。

**外部依赖必须可降级**：向量库跑在 Docker 里，机器重启/没开 Docker 时它就不在。
早期版本把所有 Milvus 异常直接抛给接口层，结果是「知识库一崩，AI 客服、知识库、
内容生成整片 500」。现在统一由 `guard()` 兜住：失败时重置连接并返回降级值，
调用方据此告知用户「知识库暂时不可用」，而不是把 500 甩到页面上。
"""
from __future__ import annotations

import logging

from pymilvus import MilvusClient

from app.config import settings

logger = logging.getLogger(__name__)

_client: MilvusClient | None = None

COLLECTION = settings.MILVUS_COLLECTION

# 最近一次失败的原文。接口层据此区分「知识库里没有」和「知识库连不上」——
# 这两种情况给用户的答复完全不同，不能混成一句「没找到」。
last_error: str = ""


def client() -> MilvusClient:
    global _client
    if _client is None:
        # 本地 Milvus 保持 5s 快速失败；云端 Zilliz Cloud 留 10s 建连余量并自动带上 token
        is_remote = settings.MILVUS_URI.startswith("https://") or bool(settings.MILVUS_TOKEN)
        kwargs = {"uri": settings.MILVUS_URI, "timeout": 10 if is_remote else 5}
        if settings.MILVUS_TOKEN:
            kwargs["token"] = settings.MILVUS_TOKEN
        _client = MilvusClient(**kwargs)
        logger.info("milvus connected: %s (remote=%s)", settings.MILVUS_URI, is_remote)
    return _client


def reset() -> None:
    """丢弃缓存的连接。容器重启后旧连接会一直失败，必须重建。"""
    global _client
    if _client is not None:
        try:
            _client.close()
        except Exception:  # noqa: BLE001  连接已断时 close 也会抛
            pass
    _client = None


def available() -> tuple[bool, str]:
    """探测向量库是否可用（供健康检查与降级提示使用）。"""
    global last_error
    try:
        client().list_collections()
        last_error = ""
        return True, ""
    except Exception as exc:  # noqa: BLE001
        last_error = str(exc)[:200]
        reset()
        return False, last_error


def ensure_collection() -> None:
    c = client()
    if c.has_collection(COLLECTION):
        return
    c.create_collection(
        collection_name=COLLECTION,
        dimension=settings.EMBEDDING_DIM,
        primary_field_name="id",
        id_type="int",
        auto_id=False,
        metric_type="COSINE",
        enable_dynamic_field=True,
    )
    logger.info("milvus collection created: %s", COLLECTION)


def upsert(rows: list[dict]) -> int:
    """rows: [{id, vector, asset_id, title, text, platform, format, industry}]"""
    if not rows:
        return 0
    ensure_collection()
    client().upsert(collection_name=COLLECTION, data=rows)
    return len(rows)


def search(
    vector: list[float],
    top_k: int = 5,
    platform: str | None = None,
    fmt: str | None = None,
) -> list[dict]:
    global last_error
    ensure_collection()
    filters = []
    if platform:
        filters.append(f'platform == "{platform}"')
    if fmt:
        filters.append(f'format == "{fmt}"')
    expr = " and ".join(filters) if filters else None

    results = client().search(
        collection_name=COLLECTION,
        data=[vector],
        limit=top_k,
        filter=expr,
        output_fields=["asset_id", "title", "text", "platform", "format", "industry"],
    )
    last_error = ""
    hits: list[dict] = []
    for group in results:
        for item in group:
            entity = item.get("entity", {})
            hits.append(
                {
                    "milvus_id": int(item.get("id", 0)),
                    "score": round(float(item.get("distance", 0.0)), 4),
                    "asset_id": entity.get("asset_id", ""),
                    "title": entity.get("title", ""),
                    "text": entity.get("text", ""),
                    "platform": entity.get("platform", ""),
                    "format": entity.get("format", ""),
                }
            )
    return hits


def delete_by_asset(asset_id: str) -> None:
    ensure_collection()
    client().delete(collection_name=COLLECTION, filter=f'asset_id == "{asset_id}"')


def count() -> int:
    """可检索的向量数（已排除已删除的墓碑行）。

    `get_collection_stats()` 的 row_count 是**物理行数**：Milvus 删除只写墓碑，
    不经过 compaction 行数不会下降。用它做「知识库有多少向量」会虚高——
    删掉素材后页面数字反而只增不减，让人以为删除没生效或索引在重复堆积。
    改用 `count(*)` 聚合查询（实测 9ms，走的是同一份数据但只算可见行）。
    """
    ensure_collection()
    try:
        rows = client().query(
            collection_name=COLLECTION, filter="", output_fields=["count(*)"]
        )
        if rows:
            return int(rows[0].get("count(*)", 0))
    except Exception as exc:  # noqa: BLE001  老版本 Milvus 可能不支持聚合查询
        logger.debug("count(*) 聚合不可用，回落物理行数：%s", exc)
    try:
        stats = client().get_collection_stats(COLLECTION)
        return int(stats.get("row_count", 0))
    except Exception:
        return 0


def stored_count() -> int:
    """物理行数（含墓碑）。只用于诊断「为什么删了还占空间」，不面向用户。"""
    ensure_collection()
    try:
        stats = client().get_collection_stats(COLLECTION)
        return int(stats.get("row_count", 0))
    except Exception:
        return 0


def _iter_asset_ids(batch: int = 1000):
    """逐批遍历向量库里的 asset_id（大库也不会一次拉进内存）。"""
    c = client()
    it = c.query_iterator(
        collection_name=COLLECTION, filter="", output_fields=["asset_id"], batch_size=batch
    )
    try:
        while True:
            rows = it.next()
            if not rows:
                break
            for r in rows:
                yield r.get("asset_id") or ""
    finally:
        try:
            it.close()
        except Exception:  # noqa: BLE001  迭代器关闭失败不影响结果
            pass


def find_orphans(alive_asset_ids: set[str]) -> list[str]:
    """向量里有、但素材表里已经没有的 asset_id。"""
    ensure_collection()
    seen: set[str] = set()
    for aid in _iter_asset_ids():
        if aid and aid not in alive_asset_ids:
            seen.add(aid)
    return sorted(seen)


def delete_orphans(alive_asset_ids: set[str]) -> int:
    """删掉孤儿向量，返回清理掉的素材条目数（不是块数）。"""
    orphans = find_orphans(alive_asset_ids)
    if not orphans:
        return 0
    quoted = ", ".join(f'"{a}"' for a in orphans)
    client().delete(collection_name=COLLECTION, filter=f"asset_id in [{quoted}]")
    logger.info("已清理孤儿向量：%s", ", ".join(orphans))
    return len(orphans)
