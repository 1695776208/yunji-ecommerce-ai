"""RAG 二阶段精排（Cross-Encoder Reranker）：粗排 Top-K → 精排 Top-N。

四层解耦中的「能力层」检索增强组件：
- 粗排（Milvus 向量 + 中文 bigram 混合检索）速度快但 Query 与文档独立编码，存在细粒度语义偏差；
- 开启 `RAG_USE_RERANK=true` 且本机存在 Cross-Encoder 模型（如 bge-reranker-large）时，
  对粗排候选做 (query, doc) 联合打分精排；
- 模型未启用、路径不存在或推理异常时自动降级保留粗排顺序，绝不阻断线上问答。
"""
from __future__ import annotations

import logging
import math
import threading
from pathlib import Path
from typing import Any, Callable

from app.config import settings

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_MODEL: Any = None
_LOAD_ERROR: str = ""
_LOAD_ATTEMPTED: bool = False


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-min(x, 60.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -60.0))
    return z / (1.0 + z)


def _get_model() -> Any:
    global _MODEL, _LOAD_ERROR, _LOAD_ATTEMPTED
    if _MODEL is not None:
        return _MODEL
    with _LOCK:
        if _MODEL is not None:
            return _MODEL
        _LOAD_ATTEMPTED = True
        model_path = settings.RAG_RERANK_MODEL_PATH
        if not model_path or not Path(model_path).exists():
            _LOAD_ERROR = f"精排模型路径不存在: {model_path}"
            return None
        try:
            from sentence_transformers import CrossEncoder

            _MODEL = CrossEncoder(model_path, device=settings.EMBEDDING_DEVICE)
            _LOAD_ERROR = ""
            logger.info("Cross-Encoder 精排模型已加载: %s", model_path)
            return _MODEL
        except Exception as exc:  # noqa: BLE001
            _LOAD_ERROR = str(exc)[:240]
            logger.warning("Cross-Encoder 加载失败（已降级使用粗排）: %s", exc)
            return None


def status() -> dict[str, Any]:
    path = settings.RAG_RERANK_MODEL_PATH
    try:
        exists = bool(path and Path(path).exists())
    except OSError:
        exists = False
    return {
        "enabled": bool(settings.RAG_USE_RERANK),
        "modelPath": path,
        "modelExists": exists,
        "loaded": _MODEL is not None,
        "attempted": _LOAD_ATTEMPTED,
        "error": _LOAD_ERROR,
    }


def rerank(
    query: str,
    hits: list[dict[str, Any]],
    top_k: int = 3,
    *,
    force: bool = False,
    scorer: Callable[[list[tuple[str, str]]], list[float]] | None = None,
) -> list[dict[str, Any]]:
    """对粗排候选执行 Cross-Encoder 二阶段精排。

    - 默认关闭（`RAG_USE_RERANK=false`）时原样返回 `hits[:top_k]`，保持零延迟回归兼容；
    - 支持传入 `scorer` 回调用于离线单测与自定义打分器验证。
    """
    if not hits:
        return []
    cap = max(1, int(top_k or 3))
    if not force and not settings.RAG_USE_RERANK and scorer is None:
        return hits[:cap]

    pairs = [(query, f"{h.get('title', '')} {h.get('text', '')}".strip()) for h in hits]
    try:
        if scorer is not None:
            raw_scores = list(scorer(pairs))
        else:
            model = _get_model()
            if model is None:
                return hits[:cap]
            raw_scores = [float(s) for s in model.predict(pairs)]
    except Exception as exc:  # noqa: BLE001
        logger.warning("Cross-Encoder 精排推理失败，退回粗排顺序: %s", exc)
        return hits[:cap]

    if len(raw_scores) != len(hits):
        return hits[:cap]

    enriched: list[dict[str, Any]] = []
    for h, raw in zip(hits, raw_scores):
        prob = round(_sigmoid(float(raw)), 4)
        item = dict(h)
        item["coarseScore"] = item.get("score", 0.0)
        item["rerankScore"] = prob
        # 融合精排语义相关性（0.8）与原始混合分（0.2），兼顾精确型号与语义排序
        item["score"] = round(prob * 0.8 + float(item["coarseScore"]) * 0.2, 4)
        enriched.append(item)

    enriched.sort(key=lambda x: x["score"], reverse=True)
    return enriched[:cap]
