"""库存与备货测算：纯函数做判定，装配层只负责取数。

口径纪律（很重要，别绕开）：

1. 系统目前没有逐日销量流水表（没有 order_items）。所以「日均销量」只能有两种来源，
   每一行都必须携带 `basis` 告诉前端这是哪种口径，绝不允许把估算值渲染成实测值：
     - `近14天实单`：orders 表里能按 product_id 归集的真实销量 / 14 天
     - `累计销量估算`：product.sales / 90 天（沿用一期一季在售期假设）
2. 单 SKU 的「趋势」只在有实单时才计算；没有流水就写 `平稳` 并把 rate 置 0，
   不靠随机波动假装有趋势。
3. 置信度由口径和样本天数决定，不是拍脑袋的 85%。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from app.services import forecast as fc

# 估算口径的在售期基准：一期按一季 90 天估日均，避免把累计销量摊成虚高日销
ESTIMATE_DAYS = 90
# 趋势/曲线窗口
SERIES_DAYS = 14
# 未来预测天数
FORECAST_DAYS = 7


def daily_avg_of(recent_qty: float, days: int, cumulative_sales: int) -> tuple[float, str]:
    """返回 (日均, 口径)。实单优先，无实单退到累计估算。"""
    if recent_qty and recent_qty > 0 and days > 0:
        return round(recent_qty / days, 2), "近14天实单"
    if cumulative_sales and cumulative_sales > 0:
        return round(cumulative_sales / ESTIMATE_DAYS, 2), "累计销量估算"
    return 0.0, "无销量"


def trend_of(series: list[float], basis: str) -> tuple[str, float]:
    """趋势只看实单序列；估算序列一律判平稳并标注原因。

    判据：后 7 天均值相对前 7 天均值的变化率，超过 ±15% 才算升/降，
    否则为平稳——避免 1 单波动被渲染成「暴涨」。
    """
    if basis != "近14天实单" or len(series) < 8:
        return "平稳", 0.0
    half = len(series) // 2
    head = series[:half]
    tail = series[-half:]
    h = sum(head) / len(head)
    t = sum(tail) / len(tail)
    if h == 0 and t == 0:
        return "平稳", 0.0
    base = h if h > 0 else 0.01
    rate = (t - h) / base
    if rate >= 0.15:
        return "上升", round(rate, 3)
    if rate <= -0.15:
        return "下降", round(rate, 3)
    return "平稳", round(rate, 3)


def confidence_of(basis: str, days_with_data: int) -> float:
    """置信度：有几天实测数据就给几成把握，估算口径不给高分。"""
    if basis == "近14天实单":
        if days_with_data >= 10:
            return 0.9
        if days_with_data >= 5:
            return 0.75
        return 0.6
    if basis == "累计销量估算":
        return 0.5
    return 0.35


def sell_through(sales: int, stock: int) -> float:
    """动销率 = 已售 / (已售 + 在库)。0~1。"""
    total = (sales or 0) + (stock or 0)
    if total <= 0:
        return 0.0
    return round((sales or 0) / total, 3)


def velocity_class(daily_avg: float, days_left: float) -> str:
    """动销分级：给运营看「这个 SKU 该抢货还是该清货」。"""
    if daily_avg <= 0:
        return "滞销"
    if daily_avg >= 5 or (daily_avg >= 2 and days_left <= 10):
        return "爆款"
    if daily_avg >= 1:
        return "畅销"
    if daily_avg >= 0.2:
        return "平销"
    return "滞销"


def suggest_date(days_left: float, lead_time: int = fc.LEAD_TIME_DAYS, today: date | None = None) -> str:
    """建议下单日：库存撑到「提前期」那天就必须下单，晚一天就断货。

    days_left <= lead_time → 今天就得下（返回今天）。
    """
    today = today or date.today()
    if days_left == float("inf") or days_left >= 999:
        return (today + timedelta(days=30)).isoformat()
    slack = max(int(days_left) - int(lead_time), 0)
    return (today + timedelta(days=slack)).isoformat()


def priority_of(level: str, restock: int, cost: float) -> int:
    """排序权重：先按缺货等级断层，同等级再按补货金额。

    等级间隔必须大于金额上限，否则「健康但金额大」的 SKU 会排到「缺货」前面
    —— 上线前实测过这个反序（缺货 1000 分 < 健康 1099 分）。
    """
    base = {"缺货": 1000, "紧急": 700, "预警": 400, "健康": 100}.get(level, 50)
    return int(base * 10_000 + min(restock * max(cost, 0), 9_999))


def curve_actual(recent: dict[str, float], days: int = SERIES_DAYS, today: date | None = None) -> list[dict]:
    """近 N 天真实销量序列（缺日补 0，这是真实值不是估算）。"""
    today = today or date.today()
    out = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        key = d.isoformat()
        out.append({"date": key, "qty": round(recent.get(key, 0), 2)})
    return out


def curve_forecast(daily_avg: float, days: int = FORECAST_DAYS, today: date | None = None) -> list[dict]:
    """未来 N 天预测：日均 × 天数，逐日累加；不引入随机扰动。"""
    today = today or date.today()
    return [
        {"date": (today + timedelta(days=i + 1)).isoformat(), "qty": round(daily_avg, 2)}
        for i in range(days)
    ]


def biz_date(ts: datetime | None) -> str:
    return (ts or datetime.now()).date().isoformat()
