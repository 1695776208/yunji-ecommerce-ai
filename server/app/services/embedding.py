"""bge-m3 向量化：支持云端 OpenAI 兼容 API（如硅基流动 BAAI/bge-m3，零本地内存）与本地懒加载单例。"""
from __future__ import annotations

import logging
import math
import threading
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

_model: Any = None
_http_client: Any = None
_lock = threading.Lock()
_infer_lock = threading.Lock()

# 词向量行清洗阈值：正常的 bge-m3 词向量每个分量都在 ±1 内，
# 实测本机模型文件的第 7155–7167 号 token 行数值高达 3.2e38（float32 量级上限），
# 一进模型就 softmax 溢出成 NaN，导致整条向量全是 NaN。
# 用 100 作阈值远离正常分布，不会误伤。
EMB_ABS_CLIP = 100.0


def _sanitize_embeddings(model: Any) -> tuple[int, list[str]]:
    """清零数值异常的 token 行；返回 (清洗行数, 被清洗的 token 文本)。

    不清洗的后果：含这些 token 的句子向量全是 NaN，Milvus 用 NaN 做余弦检索，
    距离排序失效 → 返回的「最相似」条目与问题毫无关系（即用户看到的乱召回）。
    """
    import torch

    weight = model[0].auto_model.get_input_embeddings().weight
    with torch.no_grad():
        absmax = weight.abs().max(dim=1).values
        bad = (absmax > EMB_ABS_CLIP).nonzero().flatten()
        if len(bad) == 0:
            return 0, []
        weight[bad] = 0.0
    tokens = [str(model.tokenizer.convert_ids_to_tokens(int(i))) for i in bad]
    return int(len(bad)), tokens


def get_model() -> Any:
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import SentenceTransformer

                logger.info("loading embedding model from %s", settings.EMBEDDING_MODEL_PATH)
                _model = SentenceTransformer(
                    settings.EMBEDDING_MODEL_PATH, device=settings.EMBEDDING_DEVICE
                )
                fixed, tokens = _sanitize_embeddings(_model)
                if fixed:
                    logger.warning(
                        "embedding 权重清洗：%d 行异常值已清零，涉及 token %s",
                        fixed,
                        tokens,
                    )
                logger.info("embedding model ready, dim=%s", settings.EMBEDDING_DIM)
    return _model


def _is_finite(vector: list[float]) -> bool:
    return all(v == v and -3.4e38 < v < 3.4e38 for v in vector)


def _use_cloud() -> bool:
    mode = (settings.EMBEDDING_PROVIDER or "auto").lower()
    if mode == "local":
        return False
    if mode == "cloud":
        return True
    return bool(settings.EMBEDDING_API_KEY)


def _get_http_client() -> Any:
    """复用 httpx 长连接池，避免每次 Embedding 请求重复 TLS 握手。"""
    global _http_client
    if _http_client is None:
        with _lock:
            if _http_client is None:
                import httpx

                _http_client = httpx.Client(timeout=settings.EMBEDDING_API_TIMEOUT)
    return _http_client


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 0.0:
        return vector
    return [v / norm for v in vector]


def _encode_cloud(texts: list[str], batch_size: int = 32) -> list[list[float]]:
    if not settings.EMBEDDING_API_KEY:
        raise RuntimeError("EMBEDDING_PROVIDER=cloud 但未配置 EMBEDDING_API_KEY")
    url = f"{settings.EMBEDDING_API_BASE.rstrip('/')}/embeddings"
    headers = {
        "Authorization": f"Bearer {settings.EMBEDDING_API_KEY}",
        "Content-Type": "application/json",
    }
    client = _get_http_client()
    out: list[list[float]] = []
    step = max(1, min(int(batch_size or 32), 64))
    for start in range(0, len(texts), step):
        batch = texts[start : start + step]
        resp = client.post(
            url,
            headers=headers,
            json={
                "model": settings.EMBEDDING_API_MODEL,
                "input": batch,
                "encoding_format": "float",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"云端 Embedding API 调用失败（HTTP {resp.status_code}）：{resp.text[:240]}"
            )
        payload = resp.json()
        items = sorted(payload.get("data") or [], key=lambda x: int(x.get("index", 0)))
        if len(items) != len(batch):
            raise RuntimeError(f"云端 Embedding 返回数量不匹配：期望 {len(batch)}，实际 {len(items)}")
        for item in items:
            raw_vec = [float(v) for v in item["embedding"]]
            out.append(_l2_normalize(raw_vec))
    return out


def encode(texts: list[str], batch_size: int = 8) -> list[list[float]]:
    """返回归一化向量（配合 Milvus COSINE / IP 度量）。

    出参保证有限值：万一仍有 NaN（模型或数值边界问题），抛 EncodeNotFinite，
    让调用方明确失败，而不是把 NaN 灌进 Milvus 造成乱召回。
    """
    if not texts:
        return []
    if _use_cloud():
        out = _encode_cloud(texts, batch_size=max(batch_size, 32))
    else:
        model = get_model()
        with _infer_lock:
            vectors = model.encode(
                texts,
                batch_size=batch_size,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        out = [v.tolist() for v in vectors]
    for i, vec in enumerate(out):
        if not _is_finite(vec):
            raise EncodeNotFinite(
                f"第 {i} 条文本编码得到非法向量（NaN/Inf）：{texts[i][:40]!r}"
            )
    return out


class EncodeNotFinite(RuntimeError):
    """编码结果含 NaN/Inf。宁可报错，也不把脏向量写进向量库。"""


def encode_one(text: str) -> list[float]:
    vectors = encode([text])
    return vectors[0]


def warmup() -> None:
    """启动时预热：本地模式避免首个请求卡 16 秒；云端模式仅记录状态不耗额度。"""
    if _use_cloud():
        logger.info(
            "embedding mode=cloud model=%s endpoint=%s",
            settings.EMBEDDING_API_MODEL,
            settings.EMBEDDING_API_BASE,
        )
        return
    try:
        encode(["预热"])
    except Exception as exc:  # 预热失败不阻塞启动
        logger.warning("embedding warmup failed: %s", exc)
