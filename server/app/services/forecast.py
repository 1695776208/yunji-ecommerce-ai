"""库存预测（一期规则版）：滑移平均 + 安全库存。

对齐 AGENT.md 决策：一期不引入重时序依赖，先用可解释规则；
二期把 `forecast()` 换成 darts 实现，调用方不变。
"""
from __future__ import annotations

from statistics import mean

LEAD_TIME_DAYS = 7      # 补货在途天数
SERVICE_Z = 1.65        # 95% 服务水平系数
COVER_DAYS = 14         # 健康度判定阈值：可用天数低于此时进入「预警」


def moving_average(series: list[float], window: int = 7) -> float:
    if not series:
        return 0.0
    tail = series[-window:]
    return round(mean(tail), 2)


def safety_stock(daily_avg: float, std: float = 0.0) -> int:
    """安全库存 = Z × 日需求标准差 × sqrt(提前期)。

    无历史波动（std=0）时退化为「提前期内需求的 30%」作为缓冲——
    下限必须与提前期挂钩，否则会出现「安全库存 4 件、日销 14 件」这种自相矛盾的输出。
    """
    if std > 0:
        return max(int(SERVICE_Z * std * (LEAD_TIME_DAYS ** 0.5)), int(daily_avg * 0.1))
    return int(daily_avg * LEAD_TIME_DAYS * 0.3)


def forecast(daily_sales: list[float], stock: int) -> dict:
    """输入近 N 天日销量；输出补货建议。

    补货目标口径（可解释、可对账）：
        目标库存 = 提前期需求(avg × LEAD_TIME) + 安全库存
        建议补货 = max(目标库存 - 当前库存, 0)
    即「补到刚好能撑过在途期，并留一层缓冲」，不再按 COVER_DAYS 一倍冗余备货。
    """
    avg = moving_average(daily_sales, window=7)
    if avg == 0 and daily_sales:
        avg = round(mean(daily_sales), 2)
    std = 0.0
    if len(daily_sales) > 1:
        m = mean(daily_sales)
        std = (sum((x - m) ** 2 for x in daily_sales) / len(daily_sales)) ** 0.5

    ss = safety_stock(avg, std)
    target = int(avg * LEAD_TIME_DAYS + ss)
    days_left = round(stock / avg, 1) if avg > 0 else 999.0
    restock = max(target - stock, 0)
    return {
        "dailyAvg": avg,
        "safetyStock": ss,
        "targetStock": target,
        "daysLeft": days_left,
        "restock": restock,
    }


def level_of(days_left: float, stock: int) -> str:
    if stock == 0:
        return "缺货"
    if days_left <= LEAD_TIME_DAYS:
        return "紧急"
    if days_left <= COVER_DAYS:
        return "预警"
    return "健康"


def promotion_hint(sales: int, stock: int, daily_avg: float) -> str:
    """促销建议：高库存滞销 / 畅销追加。"""
    if daily_avg > 0 and stock / daily_avg > 45 and sales < daily_avg * 20:
        return "滞销：建议做限时折扣清库存"
    if daily_avg > 5 and stock / max(daily_avg, 0.1) < 10:
        return "爆款：建议追加备货并提报活动"
    if stock > 500 and daily_avg < 1:
        return "高库存低动销：建议组合促销"
    return ""
