"""数据核查工具：把「数据到底存在哪、有几条」一次性打出来。

用法：
    cd server
    python -m app.peek            # 概览：每张表行数 + 抽样
    python -m app.peek products   # 只看某张表（全部字段）
    python -m app.peek milvus     # 只看向量库

设计原则：只读，不写库，不做任何修改。
"""
from __future__ import annotations

import sys

from sqlalchemy import text

from app.config import settings
from app.db import engine

# 表名 → 这个表存什么（给使用者看的，不是给程序看的）
TABLES: dict[str, str] = {
    "products": "商品：标题/价格/库存/图片 URL/参数描述",
    "knowledge_assets": "知识库素材：原文与平台元数据",
    "knowledge_chunks": "素材切片：切片正文 + 在 Milvus 里的主键 id",
    "storyboards": "分镜：商品、画幅、口播音色、事实清单",
    "storyboard_shots": "分镜镜头：起止时间、画面、口播、字幕",
    "video_tasks": "出片任务：状态、进度、成片文件名",
    "orders": "订单：来源渠道、金额、状态机",
    "chat_messages": "客服会话消息：角色、情感标签",
}


def _rows(sql: str) -> list[tuple]:
    with engine.begin() as conn:
        return conn.execute(text(sql)).fetchall()


def overview() -> None:
    print("=" * 78)
    print(f"MySQL  {settings.DB_HOST}:{settings.DB_PORT}  库 {settings.DB_NAME}  用户 {settings.DB_USER}")
    print("=" * 78)
    total = 0
    for table, purpose in TABLES.items():
        try:
            n = _rows(f"SELECT COUNT(*) FROM `{table}`")[0][0]
        except Exception as exc:  # noqa: BLE001  表不存在就提示
            print(f"{table:20s} 读取失败：{str(exc)[:60]}")
            continue
        total += int(n)
        print(f"{table:20s} {int(n):5d} 行   {purpose}")
    print("-" * 78)
    print(f"{'合计':20s} {total:5d} 行")

    print("\n【商品】id / 标题 / 价格 / 库存 / 有无图片")
    for r in _rows("SELECT id, title, price, stock, IF(image='','无',image) FROM products ORDER BY id"):
        print(f"  {r[0]:16s} {str(r[1])[:24]:26s} ¥{r[2]:<8g} 库存 {r[3]:<5d} {r[4]}")

    print("\n【订单】id / 渠道 / 商品 / 金额 / 状态")
    for r in _rows(
        "SELECT id, channel, LEFT(product,20), amount, status FROM orders ORDER BY created_at DESC LIMIT 8"
    ):
        print(f"  {r[0]:14s} {r[1]:6s} {str(r[2]):22s} ¥{r[3]:<7g} {r[4]}")

    print("\n【素材】id / 标题 / 切片数 / 状态")
    for r in _rows("SELECT id, title, chunks_count, status FROM knowledge_assets ORDER BY id"):
        print(f"  {r[0]:8s} {str(r[1])[:28]:30s} 切片 {r[2]:<3d} {r[3]}")

    print("\n【分镜】id / 商品 / 镜头数 / 状态")
    for r in _rows(
        "SELECT s.id, s.product_title, COUNT(t.id), s.status "
        "FROM storyboards s LEFT JOIN storyboard_shots t ON t.storyboard_id = s.id "
        "GROUP BY s.id, s.product_title, s.status ORDER BY s.id"
    ):
        print(f"  {r[0]:12s} {str(r[1])[:22]:24s} 镜头 {r[2]:<3d} {r[3]}")


def one_table(name: str) -> None:
    if name not in TABLES:
        print(f"未知表 {name}。可用：{', '.join(TABLES)}")
        return
    with engine.begin() as conn:
        result = conn.execute(text(f"SELECT * FROM `{name}` LIMIT 30"))
        cols = list(result.keys())
        rows = result.fetchall()
    print(f"{name}（{TABLES[name]}） 前 {len(rows)} 行")
    print("列：" + " | ".join(cols))
    print("-" * 78)
    for row in rows:
        print(" | ".join(str(v)[:40] for v in row))


def milvus() -> None:
    from app.services import vectorstore

    client = vectorstore.client()
    name = vectorstore.COLLECTION
    if not client.has_collection(name):
        print(f"Milvus 集合 {name} 不存在")
        return
    stats = client.get_collection_stats(collection_name=name)
    rows = client.query(
        collection_name=name,
        filter="id >= 0",
        output_fields=["asset_id", "title", "platform"],
        limit=100,
    )
    print(f"Milvus {settings.MILVUS_URI}  集合 {name}")
    print(f"  stats.row_count = {stats.get('row_count')}（含已删除未压实的记录）")
    print(f"  实际可查实体   = {len(rows)} 条")
    for r in rows:
        print(f"  {r['id']:<12} {r['asset_id']:8s} {str(r.get('title'))[:30]:32s} {r.get('platform')}")
    print("\n提示：向量本体不在这里打印（1024 维太长），用 Attu 或 pymilvus 可查。")


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "milvus":
        milvus()
    elif arg:
        one_table(arg)
    else:
        overview()
        print()
        milvus()
        print("\n可视化工具连接信息：")
        print(f"  Navicat / DBeaver / Workbench")
        print(f"  主机 127.0.0.1  端口 {settings.DB_PORT}  用户 {settings.DB_USER}  密码 {settings.DB_PASSWORD}")
        print(f"  数据库 {settings.DB_NAME}")


if __name__ == "__main__":
    main()
