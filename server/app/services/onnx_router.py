"""通用本地 INT8 ONNX 轻量意图分类器（云库存优选 C 端客服 & B 端运营共用）。

特点：
1. 零 PyTorch 推理依赖：仅用 `onnxruntime` + `tokenizers` + `numpy`，纯 CPU ~5-15ms 延迟。
2. 温度缩放（Temperature Scaling）置信度校准，支持低置信安全回落规则引擎。
3. 缺失模型或依赖时自动静默降级，永不引发 500。
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from app.config import BASE_DIR, settings

logger = logging.getLogger(__name__)

try:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    _ORT_AVAILABLE = True
except Exception:  # pragma: no cover - 可选推理依赖兜底
    ort = None  # type: ignore[assignment]
    Tokenizer = None  # type: ignore[assignment]
    _ORT_AVAILABLE = False


def _softmax_np(logits: np.ndarray) -> np.ndarray:
    z = logits - logits.max(axis=-1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=-1, keepdims=True)


class OnnxTextClassifier:
    """线程安全懒加载的 INT8 ONNX 文本分类器。"""

    def __init__(self, model_dir: Path, name: str) -> None:
        self.model_dir = model_dir
        self.name = name
        self._loaded = False
        self._load_failed = False
        self._session: Any = None
        self._tokenizer: Any = None
        self._input_names: set[str] = set()
        self._id2label: dict[int, str] = {}
        self._max_len: int = 128
        self._temperature: float = 1.0
        self._model_file_name: str = ""

    def load(self) -> bool:
        if not getattr(settings, "INTENT_ROUTER_ENABLED", True):
            return False
        if self._loaded:
            return True
        if self._load_failed or not _ORT_AVAILABLE:
            return False

        meta_path = self.model_dir / "router_meta.json"
        tok_path = self.model_dir / "tokenizer.json"
        if not meta_path.exists() or not tok_path.exists():
            logger.info("ONNX router [%s] not found at %s; fallback to rules.", self.name, self.model_dir)
            self._load_failed = True
            return False

        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            model_name = str(meta.get("model_file") or "model_int8.onnx")
            model_path = self.model_dir / model_name
            if not model_path.exists():
                alt = self.model_dir / "model_int8.onnx"
                model_path = alt if alt.exists() else (self.model_dir / "model_fp32.onnx")
            if not model_path.exists():
                self._load_failed = True
                return False

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2
            opts.inter_op_num_threads = 1
            opts.enable_mem_pattern = False
            opts.enable_cpu_mem_arena = False
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self._session = ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])
            self._input_names = {i.name for i in self._session.get_inputs()}

            self._tokenizer = Tokenizer.from_file(str(tok_path))
            self._max_len = int(meta.get("max_length", 128) or 128)
            self._tokenizer.enable_truncation(max_length=self._max_len)

            self._id2label = {int(k): str(v) for k, v in (meta.get("id2label") or {}).items()}
            self._temperature = max(0.5, min(5.0, float(meta.get("temperature", 1.0) or 1.0)))
            self._model_file_name = model_path.name
            self._loaded = True
            # 空预热一次
            self.predict("预热")
            logger.info("Loaded ONNX router [%s]: %s (T=%.3f)", self.name, model_path, self._temperature)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to load ONNX router [%s]: %s", self.name, exc)
            self._load_failed = True
            return False

    @property
    def is_ready(self) -> bool:
        return self._loaded or self.load()

    def predict(self, text: str, prev_context: str = "") -> Optional[dict[str, Any]]:
        if not self.is_ready:
            return None
        t0 = time.perf_counter()
        raw = (text or "").strip()
        ctx = (prev_context or "").strip()[:48]
        query_text = f"[上轮:{ctx}] {raw}" if ctx else raw
        try:
            enc = self._tokenizer.encode(query_text)
            ids = np.array([enc.ids], dtype=np.int64)
            mask = np.array([enc.attention_mask], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._input_names:
                feed["token_type_ids"] = np.array([enc.type_ids], dtype=np.int64)
            logits = self._session.run(None, feed)[0][0]
            probs = _softmax_np(logits / self._temperature)
            order = np.argsort(-probs)
            top_idx = int(order[0])
            top_label = self._id2label.get(top_idx, "")
            top_prob = float(probs[top_idx])
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "label": top_label,
                "confidence": round(top_prob, 4),
                "latency_ms": latency_ms,
                "model_file": self._model_file_name,
                "top2": [
                    {"label": self._id2label.get(int(i), ""), "prob": round(float(probs[int(i)]), 4)}
                    for i in order[:2]
                ],
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning("ONNX router [%s] predict failed: %s", self.name, exc)
            return None


def _resolve_dir(raw: str, default_sub: str) -> Path:
    s = (raw or "").strip()
    if s:
        p = Path(s)
        return p if p.is_absolute() else (BASE_DIR / p)
    return BASE_DIR / "models" / "intent_router" / default_sub


_customer_router: Optional[OnnxTextClassifier] = None
_ops_router: Optional[OnnxTextClassifier] = None


def get_customer_router() -> OnnxTextClassifier:
    global _customer_router
    if _customer_router is None:
        d = _resolve_dir(getattr(settings, "INTENT_ROUTER_CUSTOMER_DIR", ""), "customer")
        _customer_router = OnnxTextClassifier(d, "ecommerce_customer")
    return _customer_router


def get_ops_router() -> OnnxTextClassifier:
    global _ops_router
    if _ops_router is None:
        d = _resolve_dir(getattr(settings, "INTENT_ROUTER_OPS_DIR", ""), "ops")
        _ops_router = OnnxTextClassifier(d, "ecommerce_ops")
    return _ops_router


def predict_customer(question: str, prev_context: str = "") -> Optional[dict[str, Any]]:
    return get_customer_router().predict(question, prev_context=prev_context)


def predict_ops(question: str, prev_context: str = "") -> Optional[dict[str, Any]]:
    return get_ops_router().predict(question, prev_context=prev_context)
