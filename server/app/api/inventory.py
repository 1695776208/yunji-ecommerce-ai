"""库存预测与供销：备货预警、补货清单、动销分级。

一期没有逐日流水表，凡是用到「日均」的地方都会带上 `basis` 字段说明口径，
前端必须把它显示出来（`近14天实单` / `累计销量估算`），不允许混成一个数字。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.api.core import ApiError, ok
from app.db import get_db
from app.models import Order, Product
from app.services import forecast as fc
from app.services import inventory as inv

router = APIRouter(prefix="/inventory", tags=["库存"])

LEVELS = ("缺货", "紧急", "预警", "健康")


def _recent_qty(db: Session, since: date) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
    """返回 (商品维度近N天日销量, 整体逐日销量)。两者都来自真实 orders。"""
    start = datetime.combine(since, time.min)
    rows = (
        db.query(
            func.date(Order.created_at).label("d"),
            Order.product_id,
            func.sum(Order.qty),
        )
        .filter(Order.created_at >= start, Order.product_id != "")
        .group_by("d", Order.product_id)
        .all()
    )
    by_product: dict[str, dict[str, float]] = {}
    by_day: dict[str, float] = {}
    for d, pid, qty in rows:
        key = d.isoformat() if hasattr(d, "isoformat") else str(d)
        q = float(qty or 0)
        by_product.setdefault(pid, {})[key] = by_product.setdefault(pid, {}).get(key, 0.0) + q
        by_day[key] = by_day.get(key, 0.0) + q
    return by_product, by_day


def _row(p: Product, day_map: dict[str, float], days: int) -> dict:
    recent = sum(day_map.values())
    days_with_data = sum(1 for v in day_map.values() if v > 0)
    daily_avg, basis = inv.daily_avg_of(recent, days, p.sales)

    f = fc.forecast([daily_avg] * 7, p.stock)
    level = fc.level_of(f["daysLeft"], p.stock)
    series = inv.curve_actual(day_map, days)
    trend, rate = inv.trend_of([x["qty"] for x in series], basis)
    cost = float(p.cost or 0)
    price = float(p.price or 0)

    return {
        "id": p.id,
        "title": p.title,
        "image": p.image or "",
        "platform": p.platform,
        "status": p.status,
        "supplier": p.supplier or "",
        "source": p.source or "",
        "price": price,
        "cost": cost,
        "stock": p.stock,
        "sales": p.sales,
        "daysWithData": days_with_data,
        "dailyAvg": daily_avg,
        "basis": basis,
        "safetyStock": f["safetyStock"],
        "targetStock": f["targetStock"],
        "daysLeft": f["daysLeft"],
        "restock": f["restock"],
        "level": level,
        "trend": trend,
        "trendRate": rate,
        "confidence": inv.confidence_of(basis, days_with_data),
        "velocity": inv.velocity_class(daily_avg, f["daysLeft"]),
        "sellThrough": inv.sell_through(p.sales, p.stock),
        "stockValue": round(p.stock * cost, 2),
        "restockAmount": round(f["restock"] * cost, 2),
        "dailyRevenue": round(daily_avg * price, 2),
        "suggestDate": inv.suggest_date(f["daysLeft"]),
        "promotion": fc.promotion_hint(p.sales, p.stock, daily_avg),
        "priority": inv.priority_of(level, f["restock"], cost),
        "series": series,
        "forecast": inv.curve_forecast(daily_avg),
    }


def _rows(db: Session, scope: str, days: int) -> list[dict]:
    q = db.query(Product)
    if scope == "在售":
        q = q.filter(Product.status == "在售")
    elif scope and scope != "全部":
        q = q.filter(Product.status == scope)
    products = q.all()
    since = date.today() - timedelta(days=days - 1)
    by_product, _ = _recent_qty(db, since)
    rows = [_row(p, by_product.get(p.id, {}), days) for p in products]
    rows.sort(key=lambda r: -r["priority"])
    return rows


@router.get("/alerts")
def alerts(
    request: Request,
    threshold: int = Query(20, description="健康库存下限，低于该值也会进预警"),
    level: str = Query("", description="按等级过滤：缺货/紧急/预警/健康，空=全部"),
    scope: str = Query("在售", description="商品范围：在售/下架/全部"),
    size: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """备货预警清单：默认返回全部在售 SKU（不只是异常项），便于按等级筛选查看。"""
    rows = _rows(db, scope, inv.SERIES_DAYS)
    if threshold:
        # 库存低于人工阈值但算出来「健康」的，仍然要提醒
        for r in rows:
            if r["level"] == "健康" and r["stock"] < threshold:
                r["level"] = "预警"
                r["levelNote"] = f"库存低于人工阈值 {threshold} 件"
    counts = {lv: sum(1 for r in rows if r["level"] == lv) for lv in LEVELS}
    if level:
        if level not in LEVELS:
            raise ApiError(f"level 只能是 {'/'.join(LEVELS)} 之一")
        rows = [r for r in rows if r["level"] == level]

    return ok(
        {
            "items": rows[:size],
            "total": len(rows),
            "levels": [{"name": lv, "count": counts[lv]} for lv in LEVELS],
            "summary": {
                "total": len(rows),
                "urgent": counts["缺货"] + counts["紧急"],
                "restockTotal": sum(r["restock"] for r in rows),
            },
        },
        request,
    )


@router.get("/overview")
def overview(
    request: Request,
    scope: str = Query("在售"),
    days: int = Query(inv.SERIES_DAYS, ge=7, le=60),
    db: Session = Depends(get_db),
):
    """库存总览：KPI + 等级/平台分布 + 近 N 天实单曲线 + 未来 7 天预测。"""
    rows = _rows(db, scope, days)
    since = date.today() - timedelta(days=days - 1)
    _, by_day = _recent_qty(db, since)

    stock_total = sum(r["stock"] for r in rows)
    daily_total = round(sum(r["dailyAvg"] for r in rows), 2)
    restock_total = sum(r["restock"] for r in rows)
    stock_value = round(sum(r["stockValue"] for r in rows), 2)
    sales_total = sum(r["sales"] for r in rows)

    plat: dict[str, dict] = {}
    for r in rows:
        d = plat.setdefault(r["platform"] or "未标注", {"name": r["platform"] or "未标注", "sku": 0, "stock": 0, "stockValue": 0.0})
        d["sku"] += 1
        d["stock"] += r["stock"]
        d["stockValue"] = round(d["stockValue"] + r["stockValue"], 2)

    actual = inv.curve_actual(by_day, days)
    return ok(
        {
            "kpi": {
                "skuTotal": len(rows),
                "outOfStock": sum(1 for r in rows if r["level"] == "缺货"),
                "urgent": sum(1 for r in rows if r["level"] in ("缺货", "紧急")),
                "warning": sum(1 for r in rows if r["level"] == "预警"),
                "healthy": sum(1 for r in rows if r["level"] == "健康"),
                "stockTotal": stock_total,
                "stockValue": stock_value,
                "restockTotal": restock_total,
                "restockAmount": round(sum(r["restockAmount"] for r in rows), 2),
                # 整体可维持天数 = 总库存 / 总日均；日均口径混合时向下取整更保守
                "coverDays": round(stock_total / daily_total, 1) if daily_total > 0 else None,
                "dailyAvgTotal": daily_total,
                "forecast7d": round(daily_total * inv.FORECAST_DAYS, 1),
                "sellThrough": inv.sell_through(sales_total, stock_total),
                "avgDaysLeft": round(
                    sum(min(r["daysLeft"], 999) for r in rows) / len(rows), 1
                ) if rows else 0,
            },
            "levels": [{"name": lv, "count": sum(1 for r in rows if r["level"] == lv)} for lv in LEVELS],
            "platforms": sorted(plat.values(), key=lambda d: -d["stockValue"]),
            "trend": actual,
            "trendForecast": inv.curve_forecast(daily_total),
            "velocity": [
                {"name": v, "count": sum(1 for r in rows if r["velocity"] == v)}
                for v in ("爆款", "畅销", "平销", "滞销")
            ],
            "basisNote": "曲线为 orders 表近 %d 天真实订单销量；单 SKU 日均在无流水时按「累计销量/90 天」估算，行内 basis 字段标注口径。" % days,
            "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M"),
        },
        request,
    )


@router.get("/forecast/{product_id}")
def forecast_detail(product_id: str, request: Request, db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    if p is None:
        raise ApiError("商品不存在", status=404, code=40401)
    since = date.today() - timedelta(days=inv.SERIES_DAYS - 1)
    by_product, _ = _recent_qty(db, since)
    row = _row(p, by_product.get(p.id, {}), inv.SERIES_DAYS)
    row["explain"] = (
        f"日均 {row['dailyAvg']} 件（{row['basis']}）→ 提前期需求 "
        f"{round(row['dailyAvg'] * fc.LEAD_TIME_DAYS, 1)} 件 + 安全库存 {row['safetyStock']} 件 "
        f"= 目标库存 {row['targetStock']} 件；当前 {p.stock} 件，建议补 {row['restock']} 件。"
    )
    return ok(row, request)
