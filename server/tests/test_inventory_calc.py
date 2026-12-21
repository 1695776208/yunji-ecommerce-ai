"""库存测算纯函数单测。

这些函数直接决定「要不要补货、补多少、什么时候下单」，
口径错误会变成运营真金白银的错单，所以逐条钉死。
"""
from __future__ import annotations

import unittest
from datetime import date

from app.services import inventory as inv


class DailyAvgTest(unittest.TestCase):
    def test_prefers_real_orders(self):
        avg, basis = inv.daily_avg_of(28, 14, 9000)
        self.assertEqual(avg, 2.0)
        self.assertEqual(basis, "近14天实单")

    def test_falls_back_to_cumulative(self):
        avg, basis = inv.daily_avg_of(0, 14, 900)
        self.assertEqual(avg, 10.0)
        self.assertEqual(basis, "累计销量估算")

    def test_no_sales_at_all(self):
        self.assertEqual(inv.daily_avg_of(0, 14, 0), (0.0, "无销量"))


class TrendTest(unittest.TestCase):
    def test_up(self):
        label, rate = inv.trend_of([1, 1, 1, 1, 1, 1, 1, 4, 4, 4, 4, 4, 4, 4], "近14天实单")
        self.assertEqual(label, "上升")
        self.assertGreater(rate, 0.15)

    def test_down(self):
        label, _ = inv.trend_of([5, 5, 5, 5, 5, 5, 5, 1, 1, 1, 1, 1, 1, 1], "近14天实单")
        self.assertEqual(label, "下降")

    def test_flat(self):
        self.assertEqual(inv.trend_of([3] * 14, "近14天实单")[0], "平稳")

    def test_estimate_basis_never_claims_trend(self):
        """估算序列不能凭空报「上升」，否则就是编趋势。"""
        label, rate = inv.trend_of([1, 1, 1, 1, 9, 9, 9, 9, 9, 9, 9, 9, 9, 9], "累计销量估算")
        self.assertEqual((label, rate), ("平稳", 0.0))


class ConfidenceTest(unittest.TestCase):
    def test_estimate_is_low(self):
        self.assertLessEqual(inv.confidence_of("累计销量估算", 0), 0.5)

    def test_full_sample_is_high(self):
        self.assertGreaterEqual(inv.confidence_of("近14天实单", 12), 0.9)

    def test_monotonic_in_sample_days(self):
        vals = [inv.confidence_of("近14天实单", d) for d in (1, 5, 10)]
        self.assertEqual(vals, sorted(vals))


class VelocityTest(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(inv.velocity_class(8, 30), "爆款")
        self.assertEqual(inv.velocity_class(2, 5), "爆款")
        self.assertEqual(inv.velocity_class(1.5, 60), "畅销")
        self.assertEqual(inv.velocity_class(0.3, 60), "平销")
        self.assertEqual(inv.velocity_class(0.1, 60), "滞销")
        self.assertEqual(inv.velocity_class(0, 60), "滞销")


class SuggestDateTest(unittest.TestCase):
    def test_immediate_when_days_left_below_lead_time(self):
        today = date(2026, 12, 12)
        self.assertEqual(inv.suggest_date(2.0, lead_time=7, today=today), "2026-12-12")

    def test_future_date(self):
        today = date(2026, 12, 12)
        self.assertEqual(inv.suggest_date(10.0, lead_time=7, today=today), "2026-12-15")

    def test_unknown_stock_is_pushed_out(self):
        today = date(2026, 12, 12)
        self.assertEqual(inv.suggest_date(999.0, lead_time=7, today=today), "2027-01-11")


class SellThroughTest(unittest.TestCase):
    def test_bounds(self):
        self.assertEqual(inv.sell_through(0, 0), 0.0)
        self.assertEqual(inv.sell_through(50, 50), 0.5)
        self.assertEqual(inv.sell_through(100, 0), 1.0)


class PriorityTest(unittest.TestCase):
    def test_out_of_stock_first(self):
        self.assertGreater(
            inv.priority_of("缺货", 0, 10),
            inv.priority_of("健康", 100, 10),
        )

    def test_bigger_restock_amount_wins_within_same_level(self):
        self.assertGreater(
            inv.priority_of("紧急", 100, 8),
            inv.priority_of("紧急", 10, 8),
        )


class CurveTest(unittest.TestCase):
    def test_actual_fills_zero_and_keeps_length(self):
        today = date(2026, 12, 12)
        series = inv.curve_actual({"2026-12-12": 4}, days=14, today=today)
        self.assertEqual(len(series), 14)
        self.assertEqual(series[-1], {"date": "2026-12-12", "qty": 4})
        self.assertEqual(series[0]["qty"], 0)

    def test_forecast_starts_tomorrow(self):
        today = date(2026, 12, 12)
        fc = inv.curve_forecast(2.5, days=7, today=today)
        self.assertEqual(len(fc), 7)
        self.assertEqual(fc[0]["date"], "2026-12-13")
        self.assertTrue(all(p["qty"] == 2.5 for p in fc))


if __name__ == "__main__":
    unittest.main()
