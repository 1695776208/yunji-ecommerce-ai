"""库存预测口径回归测试（标准库 unittest，无第三方依赖）。

运行：
    cd server && python -m unittest discover -s tests -v

这些用例锁定「补货目标」的计算口径，防止后续改动把
「日均 × 目标覆盖天数」这种会造出 209 件荒谬补货量的公式改回来。
"""
from __future__ import annotations

import unittest

from app.services import forecast


def series(daily: float, days: int = 7) -> list[float]:
    """构造无波动的日均序列（std=0，走安全库存的退化分支）。"""
    return [round(daily, 2)] * days


class TestSafetyStock(unittest.TestCase):
    def test_flat_series_ties_to_lead_time(self):
        """无历史波动时，安全库存必须与提前期挂钩，而不是固定 30% 日需求。"""
        daily = 14.67
        expect = int(daily * forecast.LEAD_TIME_DAYS * 0.3)
        self.assertEqual(forecast.safety_stock(daily, std=0.0), expect)
        # 反向断言：旧口径 int(daily*0.3)=4 会造出「安全库存 4 件」的荒谬值
        self.assertGreater(forecast.safety_stock(daily, std=0.0), int(daily * 0.3))

    def test_with_std_never_below_floor(self):
        """有波动时按 Z×σ×sqrt(L) 算，但不能低于日均的 10%。"""
        self.assertGreaterEqual(forecast.safety_stock(10.0, std=0.1), 1)
        self.assertGreaterEqual(forecast.safety_stock(100.0, std=0.01), 10)

    def test_zero_demand(self):
        self.assertEqual(forecast.safety_stock(0.0), 0)


class TestForecastTarget(unittest.TestCase):
    def test_target_is_lead_time_plus_safety(self):
        daily = 58.11
        avg = forecast.moving_average(series(daily))
        ss = forecast.safety_stock(avg, 0.0)
        f = forecast.forecast(series(daily), stock=12)
        self.assertEqual(f["targetStock"], int(avg * forecast.LEAD_TIME_DAYS + ss))
        self.assertEqual(f["restock"], f["targetStock"] - 12)

    def test_regression_children_tableware(self):
        """锁定实测值：日均 14.67、库存 0 → 补 132 件（不是 209）。"""
        f = forecast.forecast(series(14.67), stock=0)
        self.assertEqual(f["safetyStock"], 30)
        self.assertEqual(f["targetStock"], 132)
        self.assertEqual(f["restock"], 132)

    def test_sufficient_stock_needs_no_restock(self):
        f = forecast.forecast(series(20.67), stock=320)
        self.assertEqual(f["restock"], 0)
        self.assertGreater(f["daysLeft"], forecast.LEAD_TIME_DAYS)

    def test_restock_never_negative(self):
        for stock in (0, 5, 100, 10000):
            self.assertGreaterEqual(forecast.forecast(series(3.0), stock)["restock"], 0)

    def test_empty_series(self):
        f = forecast.forecast([], stock=10)
        self.assertEqual(f["dailyAvg"], 0.0)
        self.assertEqual(f["restock"], 0)


class TestLevel(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(forecast.level_of(0.0, stock=0), "缺货")
        self.assertEqual(forecast.level_of(forecast.LEAD_TIME_DAYS, stock=5), "紧急")
        self.assertEqual(forecast.level_of(forecast.LEAD_TIME_DAYS + 1, stock=5), "预警")
        self.assertEqual(forecast.level_of(forecast.COVER_DAYS, stock=5), "预警")
        self.assertEqual(forecast.level_of(forecast.COVER_DAYS + 0.1, stock=5), "健康")


class TestPromotionHint(unittest.TestCase):
    def test_hot_item_gets_restock_hint(self):
        self.assertIn("爆款", forecast.promotion_hint(sales=5230, stock=12, daily_avg=58.11))

    def test_no_hint_when_healthy(self):
        self.assertEqual(forecast.promotion_hint(sales=1860, stock=320, daily_avg=20.67), "")


if __name__ == "__main__":
    unittest.main()
