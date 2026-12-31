"""轻量列迁移：SQLAlchemy 的 create_all 只建表、不补列，这里手动补。

幂等：已存在的列跳过。启动时自动执行，避免用户忘记跑 bootstrap 导致接口 500。
"""
from __future__ import annotations

import logging

from sqlalchemy import text

from app.config import settings
from app.db import engine

logger = logging.getLogger(__name__)

# (表, 列, ALTER 子句, 补列后要回填的默认值 SQL)
COLUMNS: list[tuple[str, str, str, str | None]] = [
    ("orders", "product_id", "VARCHAR(64) NOT NULL DEFAULT ''", None),
    ("orders", "qty", "INT NOT NULL DEFAULT 1", None),
    ("orders", "channel", "VARCHAR(16) NOT NULL DEFAULT '后台'", "UPDATE orders SET channel='种子' WHERE channel='后台'"),
    # 商品参数：客服回答规格问题时必须能查到真实值，不能只回「没录」
    ("products", "description", "VARCHAR(1024) NOT NULL DEFAULT ''", None),
    # 1688 导入：外部唯一键 + 货源链接 + 供应商 + 原始字段留档（不丢数据、不编造）
    ("products", "external_id", "VARCHAR(64) NOT NULL DEFAULT ''", None),
    ("products", "source_url", "VARCHAR(512) NOT NULL DEFAULT ''", None),
    ("products", "supplier", "VARCHAR(128) NOT NULL DEFAULT ''", None),
    ("products", "extra", "TEXT NULL", None),
    ("products", "import_batch", "VARCHAR(64) NOT NULL DEFAULT ''", None),
    # 毫秒时间戳：同一秒内写入的多条消息需要稳定排序
    ("chat_messages", "created_ms", "BIGINT NOT NULL DEFAULT 0", None),
    ("chat_messages", "meta", "VARCHAR(512) NOT NULL DEFAULT ''", None),
    # —— 小程序端：下单人标识 / 地址快照 / 备注 / 多商品明细 ——
    ("orders", "client_id", "VARCHAR(64) NOT NULL DEFAULT ''", None),
    ("orders", "address", "TEXT NULL", None),
    ("orders", "remark", "VARCHAR(255) NOT NULL DEFAULT ''", None),
    ("orders", "items", "TEXT NULL", None),
    # 出片过程实时说明：让前端能看到「正在生成第 2/5 镜」而不是干瞪百分比
    ("video_tasks", "note", "VARCHAR(255) NOT NULL DEFAULT ''", None),
    # 成片的画面来源：ai=逐镜模型生成，image=商品图+运镜。生成历史要能一眼分出
    # 「真 AI 逐镜」和「降级动效」，否则用户会把降级片当 AI 片汇报出去。
    ("video_tasks", "render_mode", "VARCHAR(16) NOT NULL DEFAULT ''", None),
    # 人工坐席：用户消息未被坐席读的标记（AI/坐席回复默认已读）
    ("chat_messages", "is_read", "INT NOT NULL DEFAULT 1", None),
    # 售后：客服代提退款时记下的原因（谁提的、顾客怎么说），复盘用
    ("orders", "refund_reason", "VARCHAR(255) NOT NULL DEFAULT ''", None),
    # 客服给顾客写的服务备注：换班交接靠它，不进对话消息
    ("chat_conversations", "customer_note", "VARCHAR(255) NOT NULL DEFAULT ''", None),
]

# (表, 索引名, 建索引语句)：不存在才建，幂等
INDEXES: list[tuple[str, str, str]] = [
    ("orders", "idx_orders_channel", "CREATE INDEX idx_orders_channel ON orders (channel)"),
    ("orders", "idx_orders_created_id", "CREATE INDEX idx_orders_created_id ON orders (created_at, id)"),
    ("orders", "idx_orders_status_created_id", "CREATE INDEX idx_orders_status_created_id ON orders (status, created_at, id)"),
    ("orders", "idx_orders_client_created_id", "CREATE INDEX idx_orders_client_created_id ON orders (client_id, created_at, id)"),
    ("products", "idx_products_external_id", "CREATE INDEX idx_products_external_id ON products (external_id)"),
    ("products", "idx_products_import_batch", "CREATE INDEX idx_products_import_batch ON products (import_batch)"),
    ("products", "idx_products_status_created_id", "CREATE INDEX idx_products_status_created_id ON products (status, created_at, id)"),
    ("orders", "idx_orders_client_id", "CREATE INDEX idx_orders_client_id ON orders (client_id)"),
]

# 新增的整表：create_all 不会给已存在的库补表，这里显式建（幂等）
TABLES: list[tuple[str, str]] = [
    (
        "addresses",
        """
        CREATE TABLE IF NOT EXISTS addresses (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            name VARCHAR(64) NOT NULL DEFAULT '',
            phone VARCHAR(32) NOT NULL DEFAULT '',
            region VARCHAR(128) NOT NULL DEFAULT '',
            detail VARCHAR(255) NOT NULL DEFAULT '',
            tag VARCHAR(16) NOT NULL DEFAULT '',
            is_default INT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_addresses_client (client_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "cart_items",
        """
        CREATE TABLE IF NOT EXISTS cart_items (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            qty INT NOT NULL DEFAULT 1,
            checked INT NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_cart_client (client_id),
            INDEX idx_cart_product (product_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "favorites",
        """
        CREATE TABLE IF NOT EXISTS favorites (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_fav_client (client_id),
            INDEX idx_fav_product (product_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "reviews",
        """
        CREATE TABLE IF NOT EXISTS reviews (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            nickname VARCHAR(64) NOT NULL DEFAULT '',
            rating INT NOT NULL DEFAULT 5,
            content TEXT,
            order_id VARCHAR(64) NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_reviews_product (product_id),
            INDEX idx_reviews_order (order_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "chat_conversations",
        """
        CREATE TABLE IF NOT EXISTS chat_conversations (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            status VARCHAR(16) NOT NULL DEFAULT 'ai',
            assignee VARCHAR(64) NOT NULL DEFAULT '',
            claimed_at VARCHAR(32) NOT NULL DEFAULT '',
            released_at VARCHAR(32) NOT NULL DEFAULT '',
            handoff_reason VARCHAR(255) NOT NULL DEFAULT '',
            last_message VARCHAR(255) NOT NULL DEFAULT '',
            last_role VARCHAR(16) NOT NULL DEFAULT '',
            unread INT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
            INDEX idx_conv_client (client_id),
            INDEX idx_conv_status (status)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "opinion_items",
        """
        CREATE TABLE IF NOT EXISTS opinion_items (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            external_ref VARCHAR(64) NOT NULL DEFAULT '',
            source VARCHAR(16) NOT NULL DEFAULT '外部导入',
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            product_title VARCHAR(255) NOT NULL DEFAULT '',
            nickname VARCHAR(64) NOT NULL DEFAULT '',
            rating INT NOT NULL DEFAULT 0,
            content TEXT,
            sentiment VARCHAR(8) NOT NULL DEFAULT '中性',
            reviewed_by VARCHAR(16) NOT NULL DEFAULT 'rule',
            topic VARCHAR(64) NOT NULL DEFAULT '',
            batch VARCHAR(64) NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_opinion_ref (external_ref),
            INDEX idx_opinion_product (product_id),
            INDEX idx_opinion_sentiment (sentiment),
            INDEX idx_opinion_batch (batch)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "pay_records",
        """
        CREATE TABLE IF NOT EXISTS pay_records (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            order_id VARCHAR(64) NOT NULL DEFAULT '',
            out_trade_no VARCHAR(64) NOT NULL DEFAULT '',
            transaction_id VARCHAR(64) NOT NULL DEFAULT '',
            channel VARCHAR(16) NOT NULL DEFAULT 'jsapi',
            amount_fen INT NOT NULL DEFAULT 0,
            status VARCHAR(16) NOT NULL DEFAULT '待支付',
            prepay_id VARCHAR(128) NOT NULL DEFAULT '',
            code_url VARCHAR(512) NOT NULL DEFAULT '',
            openid VARCHAR(64) NOT NULL DEFAULT '',
            client_id VARCHAR(64) NOT NULL DEFAULT '',
            note VARCHAR(255) NOT NULL DEFAULT '',
            raw TEXT,
            paid_at VARCHAR(40) NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_pay_order (order_id),
            INDEX idx_pay_out_trade_no (out_trade_no),
            INDEX idx_pay_transaction (transaction_id),
            INDEX idx_pay_channel (channel)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "miniprogram_showcases",
        """
        CREATE TABLE IF NOT EXISTS miniprogram_showcases (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            media_type VARCHAR(16) NOT NULL DEFAULT 'poster',
            source_id VARCHAR(64) NOT NULL DEFAULT '',
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            product_title VARCHAR(255) NOT NULL DEFAULT '',
            title VARCHAR(128) NOT NULL DEFAULT '',
            media_url VARCHAR(512) NOT NULL DEFAULT '',
            cover_url VARCHAR(512) NOT NULL DEFAULT '',
            placement VARCHAR(32) NOT NULL DEFAULT 'home_feed',
            sort_order INT NOT NULL DEFAULT 100,
            status VARCHAR(16) NOT NULL DEFAULT '已上架',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_showcase_placement_status (placement, status, sort_order),
            INDEX idx_showcase_product (product_id, status),
            INDEX idx_showcase_source (source_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
    (
        "poster_assets",
        """
        CREATE TABLE IF NOT EXISTS poster_assets (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            batch_id VARCHAR(64) NOT NULL DEFAULT '',
            product_id VARCHAR(64) NOT NULL DEFAULT '',
            storyboard_id VARCHAR(64) NOT NULL DEFAULT '',
            seq INT NOT NULL DEFAULT 1,
            role VARCHAR(32) NOT NULL DEFAULT '海报',
            camera VARCHAR(16) NOT NULL DEFAULT '中景',
            title VARCHAR(128) NOT NULL DEFAULT '',
            prompt TEXT,
            image_url VARCHAR(512) NOT NULL DEFAULT '',
            ratio VARCHAR(16) NOT NULL DEFAULT '9:16',
            provider VARCHAR(32) NOT NULL DEFAULT 'zhipu',
            model VARCHAR(64) NOT NULL DEFAULT 'cogview-3-flash',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_poster_batch (batch_id),
            INDEX idx_poster_product (product_id),
            INDEX idx_poster_storyboard (storyboard_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """,
    ),
]


def _existing_columns(table: str) -> set[str]:
    with engine.begin() as conn:
        rows = conn.execute(text(f"SHOW COLUMNS FROM `{table}`")).fetchall()
    return {r[0] for r in rows}


WIDEN_COLUMNS: list[tuple[str, str, str]] = [
    # 卡片消息把整张订单卡/地址卡快照存进 meta，varchar(512) 装不下会直接 500
    ("chat_messages", "meta", "TEXT"),
]


def _column_types(table: str) -> dict[str, str]:
    with engine.begin() as conn:
        rows = conn.execute(text(f"SHOW COLUMNS FROM `{table}`")).fetchall()
    return {r[0]: str(r[1]).lower() for r in rows}


def _table_exists(table: str) -> bool:
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema=:db AND table_name=:t"
            ),
            {"db": settings.DB_NAME, "t": table},
        ).scalar()
    return bool(row)


def _index_exists(table: str, index_name: str) -> bool:
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.statistics "
                "WHERE table_schema=:db AND table_name=:t AND index_name=:i"
            ),
            {"db": settings.DB_NAME, "t": table, "i": index_name},
        ).scalar()
    return bool(row)


def migrate() -> list[str]:
    """返回实际执行过的变更列表（便于日志审计）。"""
    done: list[str] = []

    for table, ddl in TABLES:
        if _table_exists(table):
            continue
        with engine.begin() as conn:
            conn.execute(text(ddl))
        done.append(f"CREATE TABLE {table}")

    for table, column, ddl, backfill in COLUMNS:
        if not _table_exists(table):
            continue
        if column in _existing_columns(table):
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE `{table}` ADD COLUMN `{column}` {ddl}"))
            if backfill:
                conn.execute(text(backfill))
        done.append(f"ALTER TABLE {table} ADD COLUMN {column}")

    # 类型扩容：只在当前类型确实装不下时才改，避免每次启动都跑一次 MODIFY
    for table, column, new_type in WIDEN_COLUMNS:
        if not _table_exists(table):
            continue
        types = _column_types(table)
        current = types.get(column, "")
        if not current or current.startswith("text"):
            continue
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE `{table}` MODIFY `{column}` {new_type} NOT NULL"))
        done.append(f"ALTER TABLE {table} MODIFY {column} {new_type}（原 {current}）")

    for table, index_name, ddl in INDEXES:
        if not _table_exists(table) or not _index_exists(table, index_name):
            try:
                with engine.begin() as conn:
                    conn.execute(text(ddl))
                done.append(ddl.split(" ON ")[0])
            except Exception as exc:  # noqa: BLE001  并发下可能已被别处建好
                logger.warning("migrate: 建索引 %s 失败：%s", index_name, exc)

    if done:
        logger.info("migrate: %s", ", ".join(done))
    return done
