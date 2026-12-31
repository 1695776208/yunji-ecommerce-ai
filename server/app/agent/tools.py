"""能力层（Capability / Tool Layer）：5 个面向运营 ReAct Agent 的 LangChain `@tool`。

工具设计原则（提升 Function Calling 准确率）：
1. 职责互斥、边界清晰：每个工具描述都明确写清「只用于什么，不用于什么」，避免模型选错工具；
2. 强类型 Pydantic `args_schema`：显式声明字段类型、范围与中文说明，压低参数幻觉率；
3. 零全局 DB 状态：通过 `build_ops_tools(db, collector)` 按请求闭包注入 SQLAlchemy Session
   与结构化卡片收集器，并发安全且可直接复用现有 `ops` / `validator` 确定性代码。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.models import Product
from app.services import ops_intent, validator

try:
    from langchain_core.tools import StructuredTool

    LANGCHAIN_TOOLS_AVAILABLE = True
except Exception:  # noqa: BLE001
    StructuredTool = None  # type: ignore[assignment]
    LANGCHAIN_TOOLS_AVAILABLE = False


class StockAlertsInput(BaseModel):
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="返回最紧急缺货/补货预警商品的条数上限，默认 5",
    )


class ProductProfileInput(BaseModel):
    keyword: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="要查询的具体商品名称关键词（如「露营椅」「保温杯」）或商品编号",
    )


class OrderMetricsInput(BaseModel):
    limit: int = Field(
        default=5,
        ge=1,
        le=20,
        description="返回最近订单明细的条数上限，默认 5",
    )


class ReviewOpinionsInput(BaseModel):
    product_keyword: str = Field(
        default="",
        max_length=64,
        description="可选商品关键词；留空字符串表示查全店评论舆情与差评样本",
    )


class AuditCopyInput(BaseModel):
    copy_text: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="待审查的营销文案、口播话术或客服回复正文",
    )
    facts_text: str = Field(
        default="",
        max_length=1000,
        description="可选商品权威事实文本（如售价、活动截止日期），用于校验价格与活动期一致性",
    )


TOOL_DESCRIPTIONS: dict[str, tuple[type[BaseModel], str]] = {
    "query_stock_alerts": (
        StockAlertsInput,
        "仅用于查询全店库存健康分布、缺货与紧急预警 SKU 排行、合计建议补货量。"
        "不要用于查单件商品毛利或查订单 GMV。",
    ),
    "query_product_profile": (
        ProductProfileInput,
        "仅用于查询某一件具体商品的档案、售价、成本、毛利率、实时库存、日均销量与可售天数。"
        "必须提供具体商品名关键词或商品ID。",
    ),
    "query_order_metrics": (
        OrderMetricsInput,
        "仅用于查询全店订单总数、状态分布、成交金额（GMV）、客单价和最近订单明细。"
        "不要用于查库存预警或评论差评。",
    ),
    "query_review_opinions": (
        ReviewOpinionsInput,
        "仅用于查询全店或指定商品的评论情感分布（正向/中性/负向）、差评率与真实差评原话样本。"
        "不提供商品关键词时返回全店舆情。",
    ),
    "audit_marketing_copy": (
        AuditCopyInput,
        "仅用于按广告法极限词、促销活动期规范、价格出处一致性对一段文案做合规门禁检查，"
        "返回逐条拦截/提醒问题清单。",
    ),
}


def list_tool_specs() -> list[dict[str, Any]]:
    """导出全部工具的元数据与 JSON Schema，供 `/api/ops/agent/tools` 与观测面板展示。"""
    specs: list[dict[str, Any]] = []
    for name, (schema, desc) in TOOL_DESCRIPTIONS.items():
        specs.append(
            {
                "name": name,
                "description": desc,
                "parameters": schema.model_json_schema(),
            }
        )
    return specs


def _find_product_by_keyword(db: Session, keyword: str) -> Product | None:
    kw = (keyword or "").strip()
    if not kw:
        return None
    direct = db.get(Product, kw)
    if direct is not None:
        return direct
    # 优先匹配「在售且有库存、销量高」的旗舰商品，避免下架 0 库存旧品抢匹配
    rows = (
        db.query(Product.id, Product.title)
        .order_by(
            (Product.status == "在售").desc(),
            (Product.stock > 0).desc(),
            Product.sales.desc(),
        )
        .all()
    )
    pairs = [(r[0], r[1]) for r in rows]
    matched = ops_intent.match_product(kw, pairs)
    if matched:
        return db.get(Product, matched[0])
    for pid, title in pairs:
        if kw in (title or ""):
            return db.get(Product, pid)
    return None


def build_ops_tools(
    db: Session,
    collector: dict[str, Any] | None = None,
) -> tuple[list[Any], dict[str, Any]]:
    """构建绑定本次请求 DB Session 的 5 个运营工具，并返回 `(lc_tools, raw_funcs)`。"""
    from app.api import ops as ops_api

    sink = collector if collector is not None else {"cards": [], "facts": [], "tools_used": []}
    sink.setdefault("cards", [])
    sink.setdefault("facts", [])
    sink.setdefault("tools_used", [])

    def _record(tool_name: str, facts_text: str, card: dict[str, Any] | None = None) -> str:
        if tool_name not in sink["tools_used"]:
            sink["tools_used"].append(tool_name)
        if facts_text:
            sink["facts"].append(f"[{tool_name}]\n{facts_text}")
        if card is not None:
            sink["cards"].append(card)
        return facts_text

    def query_stock_alerts(limit: int = 5) -> str:
        facts, card = ops_api._alerts_block(db, max(1, min(int(limit or 5), 20)))
        return _record("query_stock_alerts", facts, card)

    def query_product_profile(keyword: str) -> str:
        product = _find_product_by_keyword(db, keyword)
        if product is None:
            msg = f"未在商品库中找到与「{keyword}」匹配的商品，请核对商品名称。"
            return _record("query_product_profile", msg, None)
        row = next((r for r in ops_api._inv_rows(db) if r["id"] == product.id), None)
        facts = ops_api._product_facts(product, row)
        card = ops_api._product_card(product, row)
        return _record("query_product_profile", facts, card)

    def query_order_metrics(limit: int = 5) -> str:
        facts, card = ops_api._orders_block(db, max(1, min(int(limit or 5), 20)))
        return _record("query_order_metrics", facts, card)

    def query_review_opinions(product_keyword: str = "") -> str:
        pid = ""
        if (product_keyword or "").strip():
            prod = _find_product_by_keyword(db, product_keyword)
            if prod is not None:
                pid = prod.id
        facts, card = ops_api._reviews_block(db, pid)
        return _record("query_review_opinions", facts, card)

    def audit_marketing_copy(copy_text: str, facts_text: str = "") -> str:
        storyboard = {
            "facts": [{"id": "f1", "text": facts_text}] if (facts_text or "").strip() else [],
            "shots": [
                {
                    "seq": 1,
                    "duration": 5.0,
                    "type": "image",
                    "narration": copy_text,
                    "caption": "",
                }
            ],
        }
        findings = validator.validate(storyboard)
        blocked = validator.blocking(findings)
        summary = {
            "passed": not blocked and len(findings) == 0,
            "blocked": blocked,
            "findingCount": len(findings),
            "findings": findings,
        }
        card = {"type": "compliance", **summary}
        text = json.dumps(summary, ensure_ascii=False)
        return _record("audit_marketing_copy", text, card)

    raw_funcs = {
        "query_stock_alerts": query_stock_alerts,
        "query_product_profile": query_product_profile,
        "query_order_metrics": query_order_metrics,
        "query_review_opinions": query_review_opinions,
        "audit_marketing_copy": audit_marketing_copy,
    }

    lc_tools: list[Any] = []
    if LANGCHAIN_TOOLS_AVAILABLE and StructuredTool is not None:
        # ToolNode 在 ainvoke 中会对纯同步工具切到线程池并发执行，而 SQLAlchemy Session
        # （包括 SQLite 与 MySQL 连接）非线程安全。提供 coroutine + asyncio.Lock 让工具
        # 在原事件循环线程内串行访问同一 DB Session，既支持并行 tool_calls 又彻底杜绝跨线程冲突。
        db_lock = asyncio.Lock()

        def _wrap_async(fn):
            async def _coro(**kwargs):
                async with db_lock:
                    return fn(**kwargs)
            return _coro

        for name, fn in raw_funcs.items():
            schema, desc = TOOL_DESCRIPTIONS[name]
            lc_tools.append(
                StructuredTool.from_function(
                    func=fn,
                    coroutine=_wrap_async(fn),
                    name=name,
                    description=desc,
                    args_schema=schema,
                )
            )
    return lc_tools, raw_funcs
