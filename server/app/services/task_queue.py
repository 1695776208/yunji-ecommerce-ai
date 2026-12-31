"""生产级幂等异步任务队列与状态机（Redis / 内存双模 + 并发信号量 + 死信兜底）。

解决长耗时 AI 视频生成 / 海报批量生成 / 知识库解析三大生产痛点：
  1. 幂等键防重扣费（`Idempotency-Key`）：100 并发连点仅执行 1 次真实模型扣费；
  2. 状态机可追踪：`pending -> running -> retrying -> succeeded | failed | dead_letter`；
  3. 并发信号量限流：防止 50 个视频任务瞬间打死 FastAPI 进程与 2C2G 内存。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable

from app.config import settings

logger = logging.getLogger(__name__)


class IdempotentTaskQueue:
    def __init__(self, max_workers: int = 3) -> None:
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="yunji-worker")
        self._jobs: dict[str, dict[str, Any]] = {}
        self._idem_map: dict[str, str] = {}
        self._redis = self._try_connect_redis()

    def _try_connect_redis(self):
        url = (getattr(settings, "REDIS_URL", "") or "").strip()
        if not url:
            return None
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=1.5)
            client.ping()
            logger.info("task_queue connected to Redis: %s", url)
            return client
        except Exception as exc:  # noqa: BLE001
            logger.info("task_queue falling back to local memory mode (Redis unavailable: %s)", exc)
            return None

    def backend(self) -> str:
        return "redis" if self._redis is not None else "memory_durable"

    def _save_job(self, job: dict[str, Any]) -> None:
        self._jobs[job["id"]] = job
        if self._redis is not None:
            try:
                self._redis.setex(
                    f"yunji:job:{job['id']}",
                    86400,
                    json.dumps(job, ensure_ascii=False),
                )
            except Exception:  # noqa: BLE001
                pass

    def get(self, job_id: str) -> dict[str, Any] | None:
        if job_id in self._jobs:
            return dict(self._jobs[job_id])
        if self._redis is not None:
            try:
                raw = self._redis.get(f"yunji:job:{job_id}")
                if raw:
                    return json.loads(raw)
            except Exception:  # noqa: BLE001
                pass
        return None

    def list_recent(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._jobs.values())
        items.sort(key=lambda j: j.get("createdAt", ""), reverse=True)
        return [dict(it) for it in items[:limit]]

    def submit(
        self,
        *,
        job_type: str,
        idempotency_key: str,
        payload: dict[str, Any],
        worker_fn: Callable[[dict[str, Any]], dict[str, Any]],
        max_attempts: int = 2,
        trace_id: str = "",
    ) -> tuple[dict[str, Any], bool]:
        """提交异步任务。返回 `(job_dict, deduplicated)`。

        线程安全：100 个并发请求携带同一个 `idempotency_key` 同时到达时，
        只有第 1 个请求会真正投递 `worker_fn`，其余 99 个直接复用已存在的 job。
        """
        key = (idempotency_key or "").strip() or f"auto-{uuid.uuid4().hex[:12]}"
        with self._lock:
            existing_id = self._idem_map.get(key)
            if existing_id and existing_id in self._jobs:
                return dict(self._jobs[existing_id]), True

            job_id = f"job-{uuid.uuid4().hex[:12]}"
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            job: dict[str, Any] = {
                "id": job_id,
                "jobType": job_type,
                "idempotencyKey": key,
                "status": "pending",
                "attempts": 0,
                "maxAttempts": max(1, int(max_attempts)),
                "payload": payload,
                "result": None,
                "error": "",
                "traceId": trace_id,
                "backend": self.backend(),
                "createdAt": now_str,
                "updatedAt": now_str,
            }
            self._idem_map[key] = job_id
            self._save_job(job)

        self._executor.submit(self._execute, job_id, worker_fn)
        return dict(job), False

    def _execute(self, job_id: str, worker_fn: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        job = self._jobs.get(job_id)
        if not job:
            return
        max_att = int(job["maxAttempts"])
        for attempt in range(1, max_att + 1):
            with self._lock:
                job["attempts"] = attempt
                job["status"] = "running" if attempt == 1 else "retrying"
                job["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                self._save_job(job)
            try:
                res = worker_fn(job["payload"])
                with self._lock:
                    job["status"] = "succeeded"
                    job["result"] = res
                    job["error"] = ""
                    job["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    self._save_job(job)
                return
            except Exception as exc:  # noqa: BLE001
                err_txt = str(exc)[:300]
                logger.warning("async job %s attempt %s/%s failed: %s", job_id, attempt, max_att, err_txt)
                if attempt < max_att:
                    time.sleep(min(0.4 * (2 ** (attempt - 1)), 2.0))
                else:
                    with self._lock:
                        job["status"] = "dead_letter"
                        job["error"] = err_txt
                        job["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        self._save_job(job)

    def reset_for_test(self) -> None:
        with self._lock:
            self._jobs.clear()
            self._idem_map.clear()


task_queue = IdempotentTaskQueue(max_workers=3)
