"""语义缓存（Semantic Cache）：高频相似知识问答直接命中，降低 LLM Token 与延迟成本。

核心机制：
1. 以 `bge-m3` 归一化的查询向量做余弦相似度匹配，默认高阈值 `0.95`（宁可漏命中，绝不误命中）；
2. 按 `scope`（如商品 ID 或 `global`）隔离缓存桶，防止不同商品的相似问法串答；
3. 支持 TTL 过期（默认 3600s）与 LRU 容量淘汰；
4. 联动知识库写入/删除：只要有素材重建索引或删除，立即调用 `invalidate()` 清空缓存，彻底杜绝过期答案。
"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from typing import Any, Sequence

from app.config import settings


def _normalize(vec: Sequence[float]) -> list[float]:
    arr = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in arr))
    if norm <= 1e-12:
        return []
    return [x / norm for x in arr]


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    return sum(x * y for x, y in zip(a, b))


class SemanticCache:
    """线程安全、带作用域隔离与 TTL 的语义相似度缓存。"""

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max(16, max_entries)
        self._lock = threading.Lock()
        self._items: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._invalidations = 0
        self._seq = 0

    def _prune_expired(self, now: float) -> None:
        expired = [k for k, v in self._items.items() if v["expiresAt"] <= now]
        for k in expired:
            self._items.pop(k, None)

    def lookup(
        self,
        query_vec: Sequence[float],
        *,
        scope: str = "global",
        threshold: float | None = None,
    ) -> dict[str, Any] | None:
        if not settings.RAG_SEMANTIC_CACHE_ENABLED:
            return None
        q = _normalize(query_vec)
        if not q:
            return None
        th = settings.RAG_SEMANTIC_CACHE_THRESHOLD if threshold is None else float(threshold)
        now = time.monotonic()

        with self._lock:
            self._prune_expired(now)
            best_key = ""
            best_sim = -1.0
            for key, entry in self._items.items():
                if entry["scope"] != scope:
                    continue
                sim = _dot(q, entry["vector"])
                if sim > best_sim:
                    best_sim = sim
                    best_key = key

            if best_key and best_sim >= th:
                entry = self._items[best_key]
                self._items.move_to_end(best_key)
                self._hits += 1
                return {
                    "answer": entry["answer"],
                    "citations": list(entry["citations"]),
                    "source": entry["source"],
                    "similarity": round(best_sim, 4),
                    "cachedQuery": entry["queryText"],
                }
            self._misses += 1
            return None

    def store(
        self,
        query_vec: Sequence[float],
        *,
        answer: str,
        citations: list[dict[str, Any]],
        source: str = "knowledge+llm",
        scope: str = "global",
        query_text: str = "",
        ttl: int | None = None,
    ) -> bool:
        if not settings.RAG_SEMANTIC_CACHE_ENABLED or not (answer or "").strip():
            return False
        q = _normalize(query_vec)
        if not q:
            return False
        ttl_sec = settings.RAG_SEMANTIC_CACHE_TTL if ttl is None else max(1, int(ttl))
        now = time.monotonic()

        with self._lock:
            self._prune_expired(now)
            self._seq += 1
            key = f"{scope}:{self._seq}"
            self._items[key] = {
                "scope": scope,
                "vector": q,
                "answer": answer,
                "citations": list(citations),
                "source": source,
                "queryText": (query_text or "")[:120],
                "expiresAt": now + ttl_sec,
            }
            self._items.move_to_end(key)
            while len(self._items) > self._max_entries:
                self._items.popitem(last=False)
            return True

    def invalidate(self, scope: str | None = None) -> int:
        """知识库更新或删除素材后主动失效缓存，避免返回旧知识。"""
        with self._lock:
            if scope is None:
                removed = len(self._items)
                self._items.clear()
            else:
                keys = [k for k, v in self._items.items() if v["scope"] == scope]
                for k in keys:
                    self._items.pop(k, None)
                removed = len(keys)
            self._invalidations += 1
            return removed

    def stats(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            self._prune_expired(now)
            total = self._hits + self._misses
            return {
                "enabled": bool(settings.RAG_SEMANTIC_CACHE_ENABLED),
                "entries": len(self._items),
                "maxEntries": self._max_entries,
                "threshold": settings.RAG_SEMANTIC_CACHE_THRESHOLD,
                "ttlSec": settings.RAG_SEMANTIC_CACHE_TTL,
                "hits": self._hits,
                "misses": self._misses,
                "hitRate": round(self._hits / total, 4) if total else 0.0,
                "invalidations": self._invalidations,
            }

    def reset(self) -> None:
        with self._lock:
            self._items.clear()
            self._hits = 0
            self._misses = 0
            self._invalidations = 0


_CACHE = SemanticCache()


def lookup(
    query_vec: Sequence[float], *, scope: str = "global", threshold: float | None = None
) -> dict[str, Any] | None:
    return _CACHE.lookup(query_vec, scope=scope, threshold=threshold)


def store(
    query_vec: Sequence[float],
    *,
    answer: str,
    citations: list[dict[str, Any]],
    source: str = "knowledge+llm",
    scope: str = "global",
    query_text: str = "",
    ttl: int | None = None,
) -> bool:
    return _CACHE.store(
        query_vec,
        answer=answer,
        citations=citations,
        source=source,
        scope=scope,
        query_text=query_text,
        ttl=ttl,
    )


def invalidate(scope: str | None = None) -> int:
    return _CACHE.invalidate(scope=scope)


def stats() -> dict[str, Any]:
    return _CACHE.stats()


def reset() -> None:
    _CACHE.reset()
