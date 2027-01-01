"""运营 AI 助手 + 舆情导入：管理后台专用，不介入顾客客服。

与 `/chat/*` 的边界：
- `/chat/*` 是顾客侧客服链路（小程序、AI 自动回复、转人工、坐席接管），这里一行都不改；
- `/ops/*` 只服务店长与运营：查商品档案、查库存、查紧急预警、查订单、看评论舆情。

纪律沿用全站：数字只来自库表，大模型只负责把事实说成人话；模型不可用时退回模板并如实标注。
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.config import settings
from app.db import get_db
from app.models import OpinionItem, Order, Product, Review
from app.schemas import OpsAskIn, OpinionImportIn
from app.agent import list_tool_specs, ops_topology, run_ops_agent
from app.services import inventory as inv
from app.services import llm, ops_intent, opinion, opinion_excel

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ops", tags=["运营助手"])

PAID_STATES = ("已付款", "已发货", "已完成")

OPS_SYSTEM_PROMPT = (
    "你是「云集优选」管理后台的运营助手，只服务店长和运营人员，不接待顾客。\n"
    "必须遵守：\n"
    "1. 只用给定【数据】里的数字。库存、价格、销量、金额、天数一律照抄，不许改写、四舍五入或自行推算。\n"
    "2. 数据里没有的（例如竞品价格、下月销量预测），直接说库里没有，不要编。\n"
    "3. 先给结论，再给依据；需要动作时给一条具体动作（补多少件、哪天补、哪件该清）。\n"
    "4. 120~260 字，纯文本；需要分点时每点以「·」开头并换行，不要用 markdown 符号。\n"
    "5. 日均销量带口径（近14天实单 / 累计销量估算）时必须说出来，不许把它当成实测值。\n"
    "6. 不要出现「根据数据」「事实区块」这类系统口吻。"
)

SOURCE_LABEL = {
    "database": "商品库",
    "database+llm": "商品库 + 大模型",
    "product+llm": "商品档案 + 大模型",
    "inventory+llm": "库存测算 + 大模型",
    "orders+llm": "订单库 + 大模型",
    "reviews+llm": "评论舆情 + 大模型",
    "overview+llm": "全店汇总 + 大模型",
    "template": "模板作答（未接入大模型）",
    "react_agent+llm": "ReAct 多工具 Agent + 大模型",
    "ops_agent_fallback": "多工具离线协同兜底",
    "unsupported": "非运营问询",
}


# ---------------- 事实装配 ----------------


def _inv_rows(db: Session) -> list[dict]:
    from app.api import inventory as inv_api

    return inv_api._rows(db, "全部", inv.SERIES_DAYS)


def _product_card(p: Product, row: dict | None) -> dict:
    cost = float(p.cost or 0)
    price = float(p.price or 0)
    margin = round((price - cost) / price, 4) if price > 0 else 0
    card = {
        "type": "product",
        "id": p.id,
        "title": p.title,
        "image": p.image or "",
        "platform": p.platform,
        "status": p.status,
        "price": price,
        "cost": cost,
        "margin": margin,
        "stock": p.stock,
        "sales": p.sales,
        "supplier": p.supplier or "",
        "sourceUrl": p.source_url or "",
        "source": p.source or "",
        "description": p.description or "",
    }
    if row:
        card.update(
            {
                "level": row["level"],
                "daysLeft": row["daysLeft"],
                "restock": row["restock"],
                "dailyAvg": row["dailyAvg"],
                "basis": row["basis"],
                "suggestDate": row["suggestDate"],
                "velocity": row["velocity"],
                "promotion": row["promotion"],
                "targetStock": row["targetStock"],
                "safetyStock": row["safetyStock"],
            }
        )
    return card


def _product_facts(p: Product, row: dict | None) -> str:
    cost = float(p.cost or 0)
    price = float(p.price or 0)
    lines = [
        f"商品：{p.title}",
        f"编号：{p.id}",
        f"渠道：{p.platform}　状态：{p.status}",
        f"售价：{price:g} 元　成本：{cost:g} 元　毛利率：{round((price - cost) / price * 100, 1) if price else 0}%",
        f"库存：{p.stock} 件　累计销量：{p.sales} 件",
        f"供应商：{p.supplier or '未登记'}　货源链接：{p.source_url or '未登记'}",
    ]
    if p.description:
        lines.append(f"商品描述：{p.description[:400]}")
    if row:
        days = "无销量，无法测算" if row["daysLeft"] >= 999 else f"{row['daysLeft']} 天"
        lines.extend(
            [
                f"日均销量：{row['dailyAvg']} 件（口径：{row['basis']}）",
                f"可售天数：{days}",
                f"库存等级：{row['level']}　动销分级：{row['velocity']}",
                f"安全库存：{row['safetyStock']} 件　目标库存：{row['targetStock']} 件　建议补货：{row['restock']} 件",
                f"建议下单日：{row['suggestDate']}",
            ]
        )
        if row["promotion"]:
            lines.append(f"促销建议：{row['promotion']}")
    return "\n".join(lines)


def _alerts_block(db: Session, limit: int) -> tuple[str, dict]:
    rows = _inv_rows(db)
    on_sale = [r for r in rows if r["status"] == "在售"]
    levels = {lv: sum(1 for r in on_sale if r["level"] == lv) for lv in ("缺货", "紧急", "预警", "健康")}
    urgent = sorted(
        [r for r in on_sale if r["level"] in ("缺货", "紧急")],
        key=lambda r: -r["priority"],
    )[:limit]
    restock_total = sum(r["restock"] for r in urgent)

    lines = [
        f"在售 SKU：{len(on_sale)} 个",
        f"缺货：{levels['缺货']} 个　紧急：{levels['紧急']} 个　预警：{levels['预警']} 个　健康：{levels['健康']} 个",
        f"缺货+紧急合计：{levels['缺货'] + levels['紧急']} 个",
        f"这些 SKU 合计建议补货：{restock_total} 件",
    ]
    for r in urgent:
        days = "无销量" if r["daysLeft"] >= 999 else f"可售 {r['daysLeft']} 天"
        lines.append(
            f"· {r['title']}：库存 {r['stock']} 件，{days}，等级 {r['level']}，"
            f"建议补 {r['restock']} 件，日均 {r['dailyAvg']} 件（{r['basis']}）"
        )
    card = {
        "type": "alerts",
        "skuTotal": len(on_sale),
        "levels": [{"name": k, "count": v} for k, v in levels.items()],
        "urgentTotal": levels["缺货"] + levels["紧急"],
        "restockTotal": restock_total,
        "urgent": [
            {
                "id": r["id"],
                "title": r["title"],
                "image": r["image"],
                "stock": r["stock"],
                "level": r["level"],
                "daysLeft": r["daysLeft"],
                "restock": r["restock"],
                "dailyAvg": r["dailyAvg"],
                "basis": r["basis"],
                "suggestDate": r["suggestDate"],
            }
            for r in urgent
        ],
    }
    return "\n".join(lines), card


def _orders_block(db: Session, limit: int) -> tuple[str, dict]:
    status_rows = db.query(Order.status, func.count(Order.id)).group_by(Order.status).all()
    status_counts = [{"status": s or "未知", "count": int(c)} for s, c in status_rows]
    total = sum(c["count"] for c in status_counts)
    gmv = float(
        db.query(func.coalesce(func.sum(Order.amount), 0)).filter(Order.status.in_(PAID_STATES)).scalar() or 0
    )
    paid = sum(c["count"] for c in status_counts if c["status"] in PAID_STATES)
    recent = (
        db.query(Order).order_by(Order.created_at.desc(), Order.id.desc()).limit(limit).all()
    )
    lines = [
        f"订单总数：{total} 笔",
        "状态分布：" + "　".join(f"{c['status']} {c['count']} 笔" for c in status_counts),
        f"已付款/已发货/已完成合计：{paid} 笔",
        f"成交金额（仅已付款/已发货/已完成）：{round(gmv, 2)} 元",
        f"客单价：{round(gmv / paid, 2) if paid else 0} 元",
    ]
    for o in recent:
        lines.append(
            f"· {o.id}：{o.product} × {o.qty}，{o.amount:g} 元，{o.status}，"
            f"{o.created_at.strftime('%Y-%m-%d %H:%M') if o.created_at else '时间未知'}"
        )
    card = {
        "type": "orders",
        "total": total,
        "statusCounts": status_counts,
        "paid": paid,
        "gmv": round(gmv, 2),
        "avgOrderValue": round(gmv / paid, 2) if paid else 0,
        "recent": [
            {
                "id": o.id,
                "product": o.product,
                "qty": o.qty,
                "amount": float(o.amount or 0),
                "status": o.status,
                "customer": o.customer,
                "createdAt": o.created_at.strftime("%Y-%m-%d %H:%M") if o.created_at else "",
            }
            for o in recent
        ],
    }
    return "\n".join(lines), card


def _reviews_block(db: Session, product_id: str = "") -> tuple[str, dict]:
    s = opinion.stats(db, product_id)
    lines = [
        f"已分析评论：{s['total']} 条",
        f"正向 {s['counts']['正向']} 条　中性 {s['counts']['中性']} 条　负向 {s['counts']['负向']} 条",
        f"负向占比：{round(s['negativeRate'] * 100, 1)}%",
    ]
    for n in s["negativeSamples"][:8]:
        who = n["nickname"] or "匿名"
        lines.append(f"· [{n['productTitle'] or '未关联商品'}] {who}：{n['content'][:80]}")
    card = {"type": "reviews", **s}
    return "\n".join(lines), card


def _overview_block(db: Session) -> tuple[str, dict]:
    rows = _inv_rows(db)
    on_sale = [r for r in rows if r["status"] == "在售"]
    stock_total = sum(r["stock"] for r in on_sale)
    stock_value = round(sum(r["stockValue"] for r in on_sale), 2)
    urgent = sum(1 for r in on_sale if r["level"] in ("缺货", "紧急"))
    gmv = float(
        db.query(func.coalesce(func.sum(Order.amount), 0)).filter(Order.status.in_(PAID_STATES)).scalar() or 0
    )
    order_total = db.query(func.count(Order.id)).scalar() or 0
    op = opinion.stats(db)
    lines = [
        f"在售 SKU：{len(on_sale)} 个　库存合计：{stock_total} 件　库存成本：{stock_value} 元",
        f"缺货+紧急：{urgent} 个",
        f"订单：{order_total} 笔　成交金额：{round(gmv, 2)} 元",
        f"已分析评论：{op['total']} 条　负向占比：{round(op['negativeRate'] * 100, 1)}%",
    ]
    card = {
        "type": "kpi",
        "items": [
            {"label": "在售 SKU", "value": len(on_sale), "unit": "个"},
            {"label": "库存合计", "value": stock_total, "unit": "件"},
            {"label": "库存成本", "value": stock_value, "unit": "元"},
            {"label": "缺货+紧急", "value": urgent, "unit": "个", "tone": "danger" if urgent else "success"},
            {"label": "订单数", "value": int(order_total), "unit": "笔"},
            {"label": "成交金额", "value": round(gmv, 2), "unit": "元"},
            {"label": "已分析评论", "value": op["total"], "unit": "条"},
            {
                "label": "负向占比",
                "value": round(op["negativeRate"] * 100, 1),
                "unit": "%",
                "tone": "danger" if op["negativeRate"] >= 0.3 else "success",
            },
        ],
    }
    return "\n".join(lines), card


# ---------------- 模板兜底 ----------------


def _template_answer(kind: str, card: dict, product: Product | None) -> str:
    if kind in ("product", "stock") and product is not None:
        tail = ""
        if card.get("level") in ("缺货", "紧急"):
            tail = f"\n· 库存等级 {card['level']}，建议补 {card.get('restock', 0)} 件，最晚 {card.get('suggestDate', '')} 下单。"
        elif card.get("promotion"):
            tail = f"\n· {card['promotion']}"
        return (
            f"{product.title}：售价 {card['price']:g} 元，成本 {card['cost']:g} 元，"
            f"库存 {product.stock} 件，累计销量 {product.sales} 件。\n"
            f"· 日均 {card.get('dailyAvg', 0)} 件（{card.get('basis', '无销量')}），"
            f"可售 {card.get('daysLeft', 0)} 天。{tail}"
        )
    if kind == "alerts":
        levels = {x["name"]: x["count"] for x in card["levels"]}
        names = "、".join(f"{u['title']}（补 {u['restock']} 件）" for u in card["urgent"][:5])
        return (
            f"在售 {card['skuTotal']} 个 SKU 里，缺货 {levels['缺货']} 个、紧急 {levels['紧急']} 个，"
            f"合计 {card['urgentTotal']} 个需要处理，合计建议补货 {card['restockTotal']} 件。\n"
            f"· 优先处理：{names or '暂无'}"
        )
    if kind == "orders":
        dist = "、".join(f"{c['status']} {c['count']} 笔" for c in card["statusCounts"])
        return (
            f"订单共 {card['total']} 笔：{dist}。\n"
            f"· 成交金额 {card['gmv']} 元，客单价 {card['avgOrderValue']} 元。"
        )
    if kind == "reviews":
        c = card["counts"]
        return (
            f"已分析评论 {card['total']} 条：正向 {c['正向']}、中性 {c['中性']}、负向 {c['负向']}，"
            f"负向占比 {round(card['negativeRate'] * 100, 1)}%。\n"
            f"· 负向样本 {len(card['negativeSamples'])} 条，可在左侧列表逐条查看。"
        )
    items = "、".join(f"{i['label']} {i['value']}{i['unit']}" for i in card.get("items", []))
    return f"全店概况：{items}。"


# ---------------- 接口 ----------------


@router.get("/config")
def ops_config(request: Request):
    return ok(
        {
            "llm": {
                "configured": llm.is_configured(),
                "model": settings.LLM_MODEL,
                "note": (
                    "已接入大模型：运营问询由模型组织语言，数字全部来自库表"
                    if llm.is_configured()
                    else "未配置 LLM_API_KEY，运营问询退回模板作答"
                ),
            },
            "scope": ["product", "stock", "alerts", "orders", "reviews", "overview"],
            "note": "本助手只服务管理后台，不介入顾客客服；顾客咨询走小程序客服与客服端。",
        },
        request,
    )


@router.post("/ask")
async def ops_ask(payload: OpsAskIn, request: Request, db: Session = Depends(get_db)):
    question = (payload.question or "").strip()
    if not question:
        raise ApiError("问题不能为空", 40001, 400)

    # 先按「在售 + 有库存 + 高销量」排序从问句提取显式商品，避免下拉框残留或下架旧品劫持问句
    prod_rows = (
        db.query(Product.id, Product.title)
        .order_by(
            (Product.status == "在售").desc(),
            (Product.stock > 0).desc(),
            Product.sales.desc(),
        )
        .all()
    )
    prod_pairs = [(r[0], r[1]) for r in prod_rows]
    matched_products = ops_intent.match_products_multi(question, prod_pairs, limit=3)

    # 三级漏斗混合路由：L0 确定性规则 → L1 本地 INT8 ONNX → L2 置信度门控
    route_info = ops_intent.detect_hybrid(question, matched_product_count=len(matched_products))
    kind = str(route_info["intent"])
    if kind == "about":
        return ok(
            {
                "answer": "你好！我是云集优选管理后台的运营助手，只服务店长和运营人员。\n"
                "你可以直接问我：单品档案/毛利、哪些商品紧急要补货、最近订单与 GMV、评论口碑与差评舆情，或全店整体概览。",
                "kind": kind,
                "source": "about",
                "sourceLabel": "助手说明",
                "generated": False,
                "cards": [],
                "productId": "",
                "routerMeta": route_info,
                "askedAt": datetime.now().strftime("%H:%M"),
            },
            request,
        )
    if kind == "unsupported":
        return ok(
            {
                "answer": "这里是管理后台的运营助手，不接待顾客咨询。顾客的退款、改地址、查物流这类问题，"
                "请在小程序客服会话里处理，或让客服在客服端接管。",
                "kind": kind,
                "source": "unsupported",
                "sourceLabel": SOURCE_LABEL["unsupported"],
                "generated": False,
                "cards": [],
                "productId": "",
                "routerMeta": route_info,
                "askedAt": datetime.now().strftime("%H:%M"),
            },
            request,
        )

    limit = ops_intent.parse_limit(question)
    product: Product | None = None
    row: dict | None = None
    cards: list[dict] = []

    # 多跳 / 多意图 / 多商品复合问题（含 L1 ONNX 识别出的隐式多跳）：自动升级到 LangGraph ReAct 多工具 Agent
    if bool(route_info.get("isMultiHop")) or ops_intent.is_multi_hop(question, len(matched_products)):
        agent_res = await run_ops_agent(
            db,
            question,
            product_id=matched_products[0][0] if matched_products else (payload.productId or ""),
            max_steps=6,
        )
        src = str(agent_res.get("source") or "ops_agent_fallback")
        return ok(
            {
                "answer": agent_res["answer"],
                "kind": "multi_hop",
                "source": src,
                "sourceLabel": SOURCE_LABEL.get(src, src),
                "generated": bool(agent_res.get("generated")),
                "cards": agent_res.get("cards") or [],
                "toolsUsed": agent_res.get("toolsUsed") or [],
                "stepsCount": agent_res.get("stepsCount") or 0,
                "productId": matched_products[0][0] if matched_products else (payload.productId or ""),
                "facts": "\n\n".join(agent_res.get("facts") or []),
                "routerMeta": route_info,
                "askedAt": datetime.now().strftime("%H:%M"),
            },
            request,
        )

    # 问句里明确提到商品优先于下拉框选中的商品
    if matched_products:
        product = db.get(Product, matched_products[0][0])
    elif payload.productId:
        product = db.get(Product, payload.productId)

    if kind in ("product", "stock"):
        if product is None:
            # 没点名商品却问库存：直接给全店库存排行；若是在闲聊/未识别出商品，返回全店概览而非强推无关单品
            kind = "alerts" if kind == "stock" else "overview"
        else:
            row = next((r for r in _inv_rows(db) if r["id"] == product.id), None)
            facts = _product_facts(product, row)
            cards.append(_product_card(product, row))

    if kind in ("product", "stock") and product is not None:
        # 单品事实与卡片已在上方装配完成，切勿落入 else 被全店 overview 覆盖
        pass
    elif kind == "alerts":
        facts, card = _alerts_block(db, limit)
        cards.append(card)
    elif kind == "orders":
        facts, card = _orders_block(db, limit)
        cards.append(card)
    elif kind == "reviews":
        facts, card = _reviews_block(db, product.id if product else "")
        cards.append(card)
    elif kind == "overview":
        facts, card = _overview_block(db)
        cards.append(card)
    else:
        facts, card = _overview_block(db)
        cards.append(card)

    answer = ""
    source = "template"
    if llm.is_configured():
        try:
            text = await llm.chat(
                [
                    {"role": "system", "content": OPS_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"【数据】\n{facts}\n\n【运营问题】\n{question}\n\n【问题类型】{kind}",
                    },
                ],
                temperature=0.3,
                max_tokens=700,
            )
            answer = (text or "").strip()
            if answer:
                source = f"{'inventory' if kind in ('alerts', 'stock') else kind}+llm"
        except Exception as exc:  # noqa: BLE001  模型不可用时如实退回模板
            logger.warning("ops llm failed: %s", exc)
            answer = ""

    if not answer:
        source = "template"
        answer = _template_answer(kind, cards[-1], product)

    return ok(
        {
            "answer": answer,
            "kind": kind,
            "source": source,
            "sourceLabel": SOURCE_LABEL.get(source, source),
            "generated": source.endswith("+llm"),
            "cards": cards,
            "productId": product.id if product else "",
            "facts": facts,
            "routerMeta": route_info,
            "askedAt": datetime.now().strftime("%H:%M"),
        },
        request,
    )


def _sse_frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/ask/stream")
async def ops_ask_stream(payload: OpsAskIn, request: Request, db: Session = Depends(get_db)):
    """运营助手标准 SSE 流式接口：毫秒推送本地 ONNX 路由标签 → 先推结构化业务卡片 → 真逐 Token 流式作答。"""
    question = (payload.question or "").strip()
    if not question:
        raise ApiError("问题不能为空", 40001, 400)

    async def event_gen():
        async def emit_chunks(text: str, step: int = 4, delay: float = 0.012):
            for i in range(0, len(text), step):
                yield _sse_frame("token", {"delta": text[i : i + step]})
                if delay > 0:
                    await asyncio.sleep(delay)

        try:
            prod_rows = (
                db.query(Product.id, Product.title)
                .order_by(
                    (Product.status == "在售").desc(),
                    (Product.stock > 0).desc(),
                    Product.sales.desc(),
                )
                .all()
            )
            prod_pairs = [(r[0], r[1]) for r in prod_rows]
            matched_products = ops_intent.match_products_multi(question, prod_pairs, limit=3)

            route_info = ops_intent.detect_hybrid(question, matched_product_count=len(matched_products))
            kind = str(route_info["intent"])
            yield _sse_frame("router", {"routerMeta": route_info})

            if kind == "about":
                ans = (
                    "你好！我是云集优选管理后台的运营助手，只服务店长和运营人员。\n"
                    "你可以直接问我：单品档案/毛利、哪些商品紧急要补货、最近订单与 GMV、评论口碑与差评舆情，或全店整体概览。"
                )
                async for fr in emit_chunks(ans, step=5, delay=0.01):
                    yield fr
                yield _sse_frame("done", {
                    "answer": ans, "kind": kind, "source": "about", "sourceLabel": "助手说明",
                    "generated": False, "cards": [], "productId": "", "routerMeta": route_info,
                    "askedAt": datetime.now().strftime("%H:%M"),
                })
                return

            if kind == "unsupported":
                ans = (
                    "这里是管理后台的运营助手，不接待顾客咨询。顾客的退款、改地址、查物流这类问题，"
                    "请在小程序客服会话里处理，或让客服在客服端接管。"
                )
                async for fr in emit_chunks(ans, step=5, delay=0.01):
                    yield fr
                yield _sse_frame("done", {
                    "answer": ans, "kind": kind, "source": "unsupported", "sourceLabel": SOURCE_LABEL["unsupported"],
                    "generated": False, "cards": [], "productId": "", "routerMeta": route_info,
                    "askedAt": datetime.now().strftime("%H:%M"),
                })
                return

            if bool(route_info.get("isMultiHop")) or ops_intent.is_multi_hop(question, len(matched_products)):
                yield _sse_frame("status", {"text": "识别为多维复合问题，正在启动 LangGraph ReAct 多工具协同..."})
                agent_res = await run_ops_agent(
                    db,
                    question,
                    product_id=matched_products[0][0] if matched_products else (payload.productId or ""),
                    max_steps=6,
                )
                cards = agent_res.get("cards") or []
                if cards:
                    yield _sse_frame("cards", {"cards": cards})
                ans = str(agent_res.get("answer") or "")
                async for fr in emit_chunks(ans, step=5, delay=0.01):
                    yield fr
                src = str(agent_res.get("source") or "ops_agent_fallback")
                yield _sse_frame("done", {
                    "answer": ans, "kind": "multi_hop", "source": src, "sourceLabel": SOURCE_LABEL.get(src, src),
                    "generated": bool(agent_res.get("generated")), "cards": cards,
                    "toolsUsed": agent_res.get("toolsUsed") or [], "stepsCount": agent_res.get("stepsCount") or 0,
                    "productId": matched_products[0][0] if matched_products else (payload.productId or ""),
                    "routerMeta": route_info, "askedAt": datetime.now().strftime("%H:%M"),
                })
                return

            limit = ops_intent.parse_limit(question)
            product: Product | None = None
            row: dict | None = None
            cards: list[dict] = []
            if matched_products:
                product = db.get(Product, matched_products[0][0])
            elif payload.productId:
                product = db.get(Product, payload.productId)

            facts = ""
            if kind in ("product", "stock"):
                if product is None:
                    kind = "alerts" if kind == "stock" else "overview"
                else:
                    row = next((r for r in _inv_rows(db) if r["id"] == product.id), None)
                    facts = _product_facts(product, row)
                    cards.append(_product_card(product, row))

            if kind in ("product", "stock") and product is not None:
                pass
            elif kind == "alerts":
                facts, card = _alerts_block(db, limit)
                cards.append(card)
            elif kind == "orders":
                facts, card = _orders_block(db, limit)
                cards.append(card)
            elif kind == "reviews":
                facts, card = _reviews_block(db, product.id if product else "")
                cards.append(card)
            else:
                facts, card = _overview_block(db)
                cards.append(card)

            # 结构化数据卡片先吐给前端，用户瞬间看到真实数字，零焦虑等待大模型首字
            if cards:
                yield _sse_frame("cards", {"cards": cards})
            yield _sse_frame("status", {"text": "正在结合真实库表流式生成解读..."})

            full_parts: list[str] = []
            source = "template"
            if llm.is_configured():
                try:
                    async for delta in llm.chat_stream(
                        [
                            {"role": "system", "content": OPS_SYSTEM_PROMPT},
                            {"role": "user", "content": f"【数据】\n{facts}\n\n【运营问题】\n{question}\n\n【问题类型】{kind}"},
                        ],
                        temperature=0.3,
                        max_tokens=700,
                        scene="ops_ask_stream",
                        route=kind,
                    ):
                        full_parts.append(delta)
                        yield _sse_frame("token", {"delta": delta})
                    if full_parts:
                        source = f"{'inventory' if kind in ('alerts', 'stock') else kind}+llm"
                except Exception as exc:  # noqa: BLE001
                    logger.warning("ops stream llm failed, fallback to template: %s", exc)

            if full_parts:
                answer = "".join(full_parts).strip()
            else:
                source = "template"
                answer = _template_answer(kind, cards[-1], product)
                async for fr in emit_chunks(answer, step=5, delay=0.01):
                    yield fr

            yield _sse_frame("done", {
                "answer": answer,
                "kind": kind,
                "source": source,
                "sourceLabel": SOURCE_LABEL.get(source, source),
                "generated": source.endswith("+llm"),
                "cards": cards,
                "productId": product.id if product else "",
                "facts": facts,
                "routerMeta": route_info,
                "askedAt": datetime.now().strftime("%H:%M"),
            })
        except Exception as exc:  # noqa: BLE001
            yield _sse_frame("error", {"message": str(exc)})

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/agent/tools")
def ops_agent_tools(request: Request):
    """列出运营 ReAct Agent 已注册的全部 LangChain `@tool` 与 Pydantic 参数 Schema。"""
    return ok(
        {
            "topology": ops_topology(),
            "tools": list_tool_specs(),
        },
        request,
    )


@router.post("/agent/ask")
async def ops_agent_ask(payload: OpsAskIn, request: Request, db: Session = Depends(get_db)):
    """运营多工具 ReAct Agent 接口（LangGraph agent <-> ToolNode，支持一次问多维数据与文案合规检查）。"""
    question = (payload.question or "").strip()
    if not question:
        raise ApiError("问题不能为空", 40001, 400)

    res = await run_ops_agent(db, question, product_id=payload.productId or "")
    source = str(res.get("source") or "ops_agent_fallback")
    return ok(
        {
            "answer": res["answer"],
            "source": source,
            "sourceLabel": SOURCE_LABEL.get(source, source),
            "engine": res.get("engine", ""),
            "generated": bool(res.get("generated")),
            "toolsUsed": res.get("toolsUsed", []),
            "stepsCount": res.get("stepsCount", 0),
            "cards": res.get("cards", []),
            "facts": res.get("facts", []),
            "askedAt": datetime.now().strftime("%H:%M"),
        },
        request,
    )


@router.get("/opinions")
def opinions(request: Request, productId: str = Query(""), db: Session = Depends(get_db)):
    """舆情看板数据：分布、负向样本、按商品/来源分布，以及待导入的小程序评价与多平台评论池计数。"""
    from app.models import AcquisitionLead
    from app.services import acquisition as acq_svc

    s = opinion.stats(db, productId)
    pending = db.query(func.count(Review.id)).scalar() or 0
    s["pendingReviews"] = int(pending)

    # 统计多平台自动获客评论池各平台可导入条数
    try:
        acq_svc.ensure_demo_seed(db)
        plat_rows = (
            db.query(AcquisitionLead.platform, func.count(AcquisitionLead.id))
            .group_by(AcquisitionLead.platform)
            .all()
        )
        plat_counts = {str(p or ""): int(c or 0) for p, c in plat_rows if p}
    except Exception:  # noqa: BLE001
        plat_counts = {}
    s["platformLeadCounts"] = plat_counts
    s["pendingPlatformLeads"] = sum(plat_counts.values())
    return ok(s, request)


async def _review_negatives(db: Session, batch: str) -> int:
    """负向复核：只对本次新导入的负向条目送模型，失败保留规则结果。返回被复核的条数。

    上限 40 条：一次上传的负向通常远小于此，避免「一半有归类、一半没有」。
    """
    if not llm.is_configured():
        return 0
    rows = (
        db.query(OpinionItem)
        .filter(OpinionItem.batch == batch, OpinionItem.sentiment == "负向")
        .order_by(OpinionItem.id.asc())
        .limit(40)
        .all()
    )
    if not rows:
        return 0
    reviewed = 0
    try:
        listing = "\n".join(f"{i + 1}. {r.content}" for i, r in enumerate(rows))
        data = await llm.chat_json(
            [
                {
                    "role": "system",
                    "content": "你是电商评论分析助手。对每条评论输出 JSON："
                    '{"items":[{"index":1,"sentiment":"正向|中性|负向","topic":"问题归类，6字以内"}]}。'
                    "sentiment 必须三选一；topic 用中文短语概括（如 保温差、破损、物流慢、描述不符）。"
                    "必须为输入的每一条都输出一项，index 从 1 连续编号，不要遗漏。",
                },
                {"role": "user", "content": listing},
            ],
            temperature=0.2,
            max_tokens=2400,
        )
        for it in (data or {}).get("items", []):
            idx = int(it.get("index") or 0) - 1
            if not (0 <= idx < len(rows)):
                continue
            s = it.get("sentiment")
            if s in ("正向", "中性", "负向"):
                rows[idx].sentiment = s
            rows[idx].topic = str(it.get("topic") or "")[:64]
            rows[idx].reviewed_by = "llm"
            reviewed += 1
        db.commit()
    except Exception as exc:  # noqa: BLE001  复核失败不影响导入结果
        db.rollback()
        logger.warning("opinion llm review failed: %s", exc)
    return reviewed


@router.post("/opinions/import")
async def import_opinions(payload: OpinionImportIn, request: Request, db: Session = Depends(get_db)):
    """一键导入评论：reviews（小程序真实评价）、platform（抖音/小红书/视频号/快手多平台评论）或 paste（粘贴外部评论）。"""
    batch = f"op-{uuid.uuid4().hex[:10]}"
    if payload.source == "reviews":
        res = opinion.import_reviews(db, payload.productId, batch)
    elif payload.source == "platform":
        from app.services import acquisition as acq_svc

        acq_svc.ensure_demo_seed(db)
        res = opinion.import_platform_leads(db, payload.platform or "all", payload.productId, batch)
    elif payload.source == "paste":
        if not (payload.text or "").strip():
            raise ApiError("请先粘贴评论内容", 40043, 400)
        res = opinion.import_text(db, payload.text, payload.productId, batch, platform=payload.platform or "")
    else:
        raise ApiError("source 只能是 reviews、platform 或 paste", 40044, 400)
    db.commit()

    reviewed = await _review_negatives(db, batch) if res["imported"] else 0
    return ok({**res, "batch": batch, "reviewed": reviewed, "stats": opinion.stats(db, payload.productId)}, request)


MAX_OPINION_EXCEL_MB = 10


@router.get("/opinions/template")
def opinion_template():
    """下载空白模板：表头 + 两行示例，运营填好真实评论后再上传。"""
    return Response(
        content=opinion_excel.build_template(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="opinion-template.xlsx"'},
    )


@router.post("/opinions/import-excel")
async def import_opinions_excel(
    request: Request,
    file: UploadFile = File(...),
    productId: str = Form(""),
    platform: str = Form(""),
    db: Session = Depends(get_db),
):
    """上传 Excel 导入评论：表头靠别名识别，缺「评论内容」列直接拒绝并回显实际表头。"""
    name = (file.filename or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise ApiError(
            "只支持 .xlsx 格式；如果是 .xls 旧格式或 .csv，请先在 Excel 里另存为 .xlsx",
            40045,
            400,
        )
    raw = await file.read()
    if not raw:
        raise ApiError("文件是空的", 40046, 400)
    if len(raw) > MAX_OPINION_EXCEL_MB * 1024 * 1024:
        raise ApiError(f"表格超过 {MAX_OPINION_EXCEL_MB}MB 上限", 40047, 400)

    try:
        sheet = opinion_excel.parse_workbook(raw)
    except opinion_excel.OpinionExcelError as exc:
        raise ApiError(str(exc), 40048, 400) from exc

    items = [
        {
            "nickname": it.nickname,
            "rating": it.rating,
            "content": it.content,
            "productName": it.product_name,
        }
        for it in sheet.items
    ]
    batch = f"op-{uuid.uuid4().hex[:10]}"
    excel_source = opinion.resolve_platform_source(platform, default="Excel导入")
    # 表里写了商品就用表里的；表里没写才用弹窗里选的关联商品兜底
    res = opinion.import_items(db, items, batch, excel_source, default_product_id=productId)
    db.commit()

    reviewed = await _review_negatives(db, batch) if res["imported"] else 0
    return ok(
        {
            **res,
            "parsed": len(sheet.items),
            "skipped": sheet.skipped,
            "blankRows": sheet.blank_rows,
            "totalRows": sheet.total_rows,
            "sheetName": sheet.sheet_name,
            "headers": sheet.headers,
            "mapping": sheet.mapping,
            "ignored": sheet.ignored,
            "unknown": sheet.unknown,
            "warnings": sheet.warnings,
            "fileName": file.filename or "",
            "batch": batch,
            "reviewed": reviewed,
            "stats": opinion.stats(db, ""),
        },
        request,
    )


@router.delete("/opinions")
def clear_opinions(request: Request, batch: str = Query(""), db: Session = Depends(get_db)):
    n = opinion.clear(db, batch)
    db.commit()
    return ok({"deleted": n}, request)
