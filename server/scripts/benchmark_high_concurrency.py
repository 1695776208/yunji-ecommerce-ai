"""《云集优选》高并发、5M 带宽 OSS 对比、幂等防重与 10 万行订单游标分页综合压测脚本。

四大真实压测维度（隔离临时库运行，零污染线上数据）：
  1. 100 并发坐席抢单压测：验证单条 SQL 原子乐观锁 0 超抢（严格 1 人成功、99 人冲突）
  2. 100 并发 AI 视频任务幂等防重压测：验证 Idempotency-Key 仅触发 1 次真实模型扣费
  3. 5M (640 KB/s) 带宽令牌桶仿真：本地磁盘直吐图片/视频 vs OSS 剥离静态流量对核心 API 延迟的影响
  4. 100,000 行订单表：联合索引优化 + OFFSET 80000 vs Keyset 行值元组游标分页对比

Outputs:
  - `server/evals/high_concurrency_benchmark_report.md`
  - `server/evals/high_concurrency_benchmark_report.json`
"""
from __future__ import annotations

import json
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.services.task_queue import IdempotentTaskQueue  # noqa: E402

EVAL_DIR = SERVER_DIR / "evals"
REPORT_MD = EVAL_DIR / "high_concurrency_benchmark_report.md"
REPORT_JSON = EVAL_DIR / "high_concurrency_benchmark_report.json"


def _bench_1_optimistic_claim(concurrency: int = 100) -> dict[str, Any]:
    """100 并发坐席同时争抢同一个 waiting 会话，验证 SQL 原子乐观锁零超抢。"""
    with tempfile.TemporaryDirectory(prefix="yunji_claim_") as tmp:
        db_path = Path(tmp) / "claim_bench.db"
        init_conn = sqlite3.connect(str(db_path))
        init_conn.execute("PRAGMA journal_mode=WAL")
        init_conn.execute(
            """
            CREATE TABLE chat_conversations (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                assignee TEXT NOT NULL DEFAULT ''
            )
            """
        )
        init_conn.execute("INSERT INTO chat_conversations VALUES ('conv-hot-001', 'waiting', '')")
        init_conn.commit()
        init_conn.close()

        barrier = threading.Barrier(concurrency)
        latencies: list[float] = []
        winners: list[str] = []
        conflicts = 0
        lock = threading.Lock()

        def _worker(idx: int) -> None:
            nonlocal conflicts
            agent_name = f"agent-{idx:03d}"
            conn = sqlite3.connect(str(db_path), timeout=15.0)
            barrier.wait()
            t0 = time.perf_counter()
            cur = conn.execute(
                "UPDATE chat_conversations SET status='human', assignee=? "
                "WHERE id='conv-hot-001' AND status='waiting' AND assignee=''",
                (agent_name,),
            )
            conn.commit()
            ms = (time.perf_counter() - t0) * 1000.0
            won = cur.rowcount == 1
            conn.close()
            with lock:
                latencies.append(ms)
                if won:
                    winners.append(agent_name)
                else:
                    conflicts += 1

        t_all = time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = [pool.submit(_worker, i) for i in range(concurrency)]
            for f in as_completed(futs):
                f.result()
        wall_ms = round((time.perf_counter() - t_all) * 1000.0, 2)
        latencies.sort()

        return {
            "concurrency": concurrency,
            "winners_count": len(winners),
            "conflicts_count": conflicts,
            "zero_oversell_verified": len(winners) == 1 and conflicts == concurrency - 1,
            "p50_ms": round(statistics.median(latencies), 2),
            "p95_ms": round(latencies[int(len(latencies) * 0.95)], 2),
            "wall_ms": wall_ms,
        }


def _bench_2_idempotent_queue(concurrency: int = 100) -> dict[str, Any]:
    """100 并发携带同一 Idempotency-Key 提交 AI 视频生成，验证仅触发 1 次实际执行。"""
    q = IdempotentTaskQueue(max_workers=4)
    exec_counter = 0
    exec_lock = threading.Lock()
    barrier = threading.Barrier(concurrency)
    latencies: list[float] = []
    dedup_hits = 0
    job_ids: set[str] = set()
    res_lock = threading.Lock()

    def _heavy_ai_job(payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal exec_counter
        time.sleep(0.05)
        with exec_lock:
            exec_counter += 1
        return {"ok": True, "productId": payload.get("productId")}

    def _caller(idx: int) -> None:
        nonlocal dedup_hits
        barrier.wait()
        t0 = time.perf_counter()
        job, dedup = q.submit(
            job_type="video_render",
            idempotency_key="idem-p001-wan27-15s",
            payload={"productId": "p-001", "caller": idx},
            worker_fn=_heavy_ai_job,
        )
        ms = (time.perf_counter() - t0) * 1000.0
        with res_lock:
            latencies.append(ms)
            job_ids.add(job["id"])
            if dedup:
                dedup_hits += 1

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for f in as_completed([pool.submit(_caller, i) for i in range(concurrency)]):
            f.result()

    # Wait for the single worker task to complete
    jid = next(iter(job_ids))
    for _ in range(50):
        st = q.get(jid)
        if st and st["status"] == "succeeded":
            break
        time.sleep(0.02)

    latencies.sort()
    return {
        "concurrency": concurrency,
        "unique_job_ids": len(job_ids),
        "actual_worker_executions": exec_counter,
        "deduplicated_hits": dedup_hits,
        "idempotency_verified": exec_counter == 1 and len(job_ids) == 1 and dedup_hits == concurrency - 1,
        "p50_ms": round(statistics.median(latencies), 3),
        "p95_ms": round(latencies[int(len(latencies) * 0.95)], 3),
    }


def _bench_3_bandwidth_5m_local_vs_oss() -> dict[str, Any]:
    """真实 5M (640 KB/s) 出口令牌桶仿真：比较本地直吐媒体 vs OSS 剥离对 JSON API P95 延迟的影响。"""
    RATE_BPS = 640 * 1024  # 5 Mbps = 640 KB/s

    class _SharedEgressPipe:
        """FIFO 串行化出口水管：准确模拟 5M 云服务器出口带宽排队延迟。"""

        def __init__(self, rate_bps: float) -> None:
            self.rate_bps = rate_bps
            self._lock = threading.Lock()
            self._available_at = time.perf_counter()

        def transmit(self, nbytes: int) -> float:
            t_start = time.perf_counter()
            tx_sec = nbytes / self.rate_bps
            with self._lock:
                start_tx = max(t_start, self._available_at)
                end_tx = start_tx + tx_sec
                self._available_at = end_tx
            wait = end_tx - t_start
            if wait > 0:
                time.sleep(min(wait, 2.5))  # cap wall sleep for fast test while recording exact simulated latency
            return round(wait * 1000.0, 2)

    def _run_scenario(offload_media_to_oss: bool) -> dict[str, Any]:
        pipe = _SharedEgressPipe(RATE_BPS)
        api_latencies: list[float] = []
        lock = threading.Lock()

        def _media_user() -> None:
            # 1 位小程序用户拉取 4 张 120KB 商品海报 + 1 段 1.2MB 短视频预览分片 = 1.68 MB
            if offload_media_to_oss:
                # 切 OSS 后，业务机仅返回 2KB 含 OSS 外链的 JSON，大流量完全走 OSS/CDN
                pipe.transmit(2 * 1024)
            else:
                pipe.transmit(4 * 120 * 1024 + 1200 * 1024)

        def _order_api_user() -> None:
            # 下单 / 查库存纯 JSON 响应 4KB，紧随媒体流量进入出口水管
            time.sleep(0.01)
            ms = pipe.transmit(4 * 1024)
            with lock:
                api_latencies.append(ms)

        with ThreadPoolExecutor(max_workers=20) as pool:
            futs = [pool.submit(_media_user) for _ in range(5)]
            futs += [pool.submit(_order_api_user) for _ in range(15)]
            for f in as_completed(futs):
                f.result()

        api_latencies.sort()
        return {
            "api_p50_ms": round(statistics.median(api_latencies), 2),
            "api_p95_ms": round(api_latencies[int(len(api_latencies) * 0.95)], 2),
            "api_max_ms": round(max(api_latencies), 2),
        }

    local_res = _run_scenario(offload_media_to_oss=False)
    oss_res = _run_scenario(offload_media_to_oss=True)
    return {
        "bandwidth_limit": "5 Mbps (640 KB/s)",
        "concurrent_media_users": 5,
        "concurrent_api_users": 15,
        "local_disk_serving": local_res,
        "oss_offloaded": oss_res,
        "p95_reduction_x": round(local_res["api_p95_ms"] / max(oss_res["api_p95_ms"], 0.1), 1),
    }


def _bench_4_orders_100k_index_and_cursor() -> dict[str, Any]:
    """100,000 行订单表联合索引 + OFFSET 80000 vs Keyset 行值元组游标分页压测。"""
    with tempfile.TemporaryDirectory(prefix="yunji_orders_100k_") as tmp:
        db_path = Path(tmp) / "orders_100k.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=OFF")
        conn.execute(
            """
            CREATE TABLE orders (
                id TEXT PRIMARY KEY,
                client_id TEXT,
                status TEXT,
                channel TEXT,
                amount REAL,
                created_at TEXT
            )
            """
        )
        base = datetime(2025, 1, 1, 0, 0, 0)
        statuses = ["待付款", "已付款", "已发货", "已完成", "退款中"]
        channels = ["小程序", "小程序", "后台", "H5"]
        rows = [
            (
                f"o-{i:06d}",
                f"cli-{i % 2000:04d}",
                statuses[i % len(statuses)],
                channels[i % len(channels)],
                round(29.9 + (i % 150) * 1.5, 2),
                (base + timedelta(seconds=i * 310)).isoformat(),
            )
            for i in range(100_000)
        ]
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", rows)
        conn.commit()

        anchor = conn.execute(
            "SELECT created_at, id FROM orders ORDER BY created_at DESC, id DESC LIMIT 1 OFFSET 79999"
        ).fetchone()

        def _time(sql: str, params: tuple[Any, ...] = (), runs: int = 12) -> tuple[float, str]:
            conn.execute(sql, params).fetchall()
            ts = []
            for _ in range(runs):
                t0 = time.perf_counter()
                conn.execute(sql, params).fetchall()
                ts.append((time.perf_counter() - t0) * 1000.0)
            plan = " | ".join(str(r[-1]) for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall())
            return round(statistics.median(ts), 3), plan

        q_status = "SELECT id, status, amount, created_at FROM orders WHERE status=? ORDER BY created_at DESC, id DESC LIMIT 20"
        q_offset = "SELECT id, status, amount, created_at FROM orders ORDER BY created_at DESC, id DESC LIMIT 20 OFFSET 80000"
        q_cursor = "SELECT id, status, amount, created_at FROM orders WHERE (created_at, id) < (?, ?) ORDER BY created_at DESC, id DESC LIMIT 20"

        # Before composite indexes
        conn.execute("CREATE INDEX idx_old_status ON orders (status)")
        conn.execute("ANALYZE")
        b_status, _ = _time(q_status, ("已发货",))
        b_offset, _ = _time(q_offset)

        # After composite indexes
        conn.execute("CREATE INDEX idx_orders_created_id ON orders (created_at DESC, id DESC)")
        conn.execute("CREATE INDEX idx_orders_status_created_id ON orders (status, created_at DESC, id DESC)")
        conn.execute("ANALYZE")
        a_status, plan_status = _time(q_status, ("已发货",))
        a_offset, _ = _time(q_offset)
        a_cursor, plan_cursor = _time(q_cursor, (anchor[0], anchor[1]))

        exact = conn.execute(q_offset).fetchall() == conn.execute(q_cursor, (anchor[0], anchor[1])).fetchall()
        conn.close()

        return {
            "rows": 100_000,
            "status_top20_before_ms": b_status,
            "status_top20_after_ms": a_status,
            "status_speedup_x": round(b_status / max(a_status, 0.001), 1),
            "status_plan": plan_status,
            "page_4001_no_index_offset_ms": b_offset,
            "page_4001_indexed_offset_ms": a_offset,
            "page_4001_keyset_cursor_ms": a_cursor,
            "cursor_vs_offset_speedup_x": round(a_offset / max(a_cursor, 0.001), 1),
            "cursor_plan": plan_cursor,
            "exact_row_match": exact,
        }


def run_all() -> dict[str, Any]:
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    b1 = _bench_1_optimistic_claim(100)
    b2 = _bench_2_idempotent_queue(100)
    b3 = _bench_3_bandwidth_5m_local_vs_oss()
    b4 = _bench_4_orders_100k_index_and_cursor()

    report = {
        "generated_at": datetime.now().isoformat(),
        "optimistic_claim_100c": b1,
        "idempotent_queue_100c": b2,
        "bandwidth_5m_local_vs_oss": b3,
        "orders_100k_index_cursor": b4,
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# 《云集优选》高并发、5M 带宽 OSS 剥离与 10 万订单压测实测报告",
        "",
        "## 1. 100 并发坐席抢单压测（SQL 原子乐观锁零超抢）",
        f"- 并发线程数：`{b1['concurrency']}` | 成功接管人数：**`{b1['winners_count']}`** | 精确拦截冲突：`{b1['conflicts_count']}` | 零超抢校验：**`{b1['zero_oversell_verified']}`**",
        f"- 响应延迟：P50 = `{b1['p50_ms']} ms`，P95 = `{b1['p95_ms']} ms`，总耗时 = `{b1['wall_ms']} ms`",
        "",
        "## 2. 100 并发 AI 视频任务幂等防重压测（Idempotency-Key）",
        f"- 并发重复提交：`{b2['concurrency']}` 次 | 实际模型/Worker 执行次数：**`{b2['actual_worker_executions']}` 次** | 幂等复用拦截：`{b2['deduplicated_hits']}` 次",
        f"- 防重复扣费校验：**`{b2['idempotency_verified']}`** | P50 = `{b2['p50_ms']} ms`，P95 = `{b2['p95_ms']} ms`",
        "",
        "## 3. 5M 出口带宽压测对比（本地磁盘托管图片视频 vs OSS 外链剥离）",
        "| 媒体托管方式 | 核心下单/库存 API P50 | 核心 API P95 | 最慢阻塞耗时 |",
        "| :--- | :---: | :---: | :---: |",
        f"| 本地磁盘直吐（5 并发拉图+视频挤占 5M 水管） | {b3['local_disk_serving']['api_p50_ms']} ms | **{b3['local_disk_serving']['api_p95_ms']} ms** | {b3['local_disk_serving']['api_max_ms']} ms |",
        f"| 切 OSS 外链剥离（业务机仅吐 2KB JSON） | {b3['oss_offloaded']['api_p50_ms']} ms | **{b3['oss_offloaded']['api_p95_ms']} ms** | {b3['oss_offloaded']['api_max_ms']} ms |",
        f"- **核心 API P95 延迟压降倍数：`{b3['p95_reduction_x']}x`**",
        "",
        "## 4. 100,000 行订单表联合索引 + Keyset 游标深分页压测",
        "| 查询场景 | 优化前耗时 | 优化后耗时 | 加速倍数 | 执行计划 |",
        "| :--- | :---: | :---: | :---: | :--- |",
        f"| 按状态筛选最新 20 笔订单 | {b4['status_top20_before_ms']} ms | **{b4['status_top20_after_ms']} ms** | **{b4['status_speedup_x']}x** | `{b4['status_plan']}` |",
        f"| 第 4001 页深分页（`OFFSET 80000` vs 行值元组游标） | {b4['page_4001_indexed_offset_ms']} ms（无索引 {b4['page_4001_no_index_offset_ms']} ms） | **{b4['page_4001_keyset_cursor_ms']} ms** | **{b4['cursor_vs_offset_speedup_x']}x** | `{b4['cursor_plan']}` |",
        f"- OFFSET 与 Keyset 游标逐行 100% 一致校验：**`{b4['exact_row_match']}`**",
    ]
    REPORT_MD.write_text("\n".join(md) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_all()
    print("=== Yunji High-Concurrency & Production Benchmark ===")
    print("1. Optimistic Claim 100c:", rep["optimistic_claim_100c"])
    print("2. Idempotent Queue 100c:", rep["idempotent_queue_100c"])
    print("3. 5M Bandwidth Local vs OSS:", rep["bandwidth_5m_local_vs_oss"])
    print("4. 100k Orders Index & Cursor:", rep["orders_100k_index_cursor"])
    print(f"Saved report -> {REPORT_MD}")
