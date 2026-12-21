"""分镜校验门禁回归测试（标准库 unittest，无第三方依赖）。

运行：
    cd server && python -m unittest discover -s tests -t . -v

门禁的两种误判后果不对称：
- 假阳性（实际合规却报 block）→ 误拦正常内容，用户会觉得工具难用；
- 假阴性（实际违规却放过）→ 违规内容直接出片，是广告法风险。
因此这里两类都锁：正例必须不报，反例必须报，且级别必须是 block。
"""
from __future__ import annotations

import unittest

from app.services import validator

FACTS = [
    {"id": "f1", "text": "便携折叠露营椅，售价 89 元，承重 150 公斤，重量 2.1 公斤。"},
    {"id": "f2", "text": "600D 牛津布面料，附收纳袋，可挂椅背。"},
]


def board(*shots: dict, facts: list | None = None) -> dict:
    return {"facts": FACTS if facts is None else facts, "shots": list(shots)}


def shot(seq: int, duration: float = 3.0, caption: str = "", narration: str = "", **kw) -> dict:
    return {"seq": seq, "duration": duration, "caption": caption, "narration": narration,
            "type": kw.pop("type", "image"), **kw}


def levels(findings: list[dict]) -> list[str]:
    return [f["level"] for f in findings]


class TestLimitWords(unittest.TestCase):
    def test_blocks_ad_law_extreme_word(self):
        f = validator.validate(board(shot(0, caption="全网最好用的露营椅")))
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any("极限词" in x["problem"] for x in f))
        self.assertTrue(any(x["field"] == "caption" for x in f), "必须指出出错字段")

    def test_ordinal_usage_is_not_extreme_word(self):
        """「第一步 / 第一次」是序数，不能误判为「第一」极限词。"""
        f = validator.validate(board(shot(0, narration="第一次露营也能单手展开，第一步先撑开椅腿。")))
        self.assertFalse(validator.blocking(f), f"误报：{f}")

    def test_first_feeling_is_not_extreme_word(self):
        """「第一感觉 / 第一时间」是口语序数，不是排他性宣称（真机误报回归）。"""
        f = validator.validate(
            board(shot(0, duration=3.0, narration="坐上去第一感觉是稳，第一时间就能展开。"))
        )
        self.assertFalse(validator.blocking(f), f"误报：{f}")

    def test_exclusive_claim_still_blocks(self):
        """真正的排他宣称必须继续拦截，不能被上面的排除表放过去。"""
        for text in ("行业第一品牌", "全网销量第一", "我们是第一"):
            f = validator.validate(board(shot(0, duration=3.0, narration=text)))
            self.assertTrue(validator.blocking(f), f"漏报：{text}")

    def test_clean_copy_passes(self):
        f = validator.validate(board(shot(0, duration=3.0, caption="周末不想挤商场？")))
        self.assertFalse(validator.blocking(f))


class TestPriceProvenance(unittest.TestCase):
    def test_price_matching_facts_passes(self):
        f = validator.validate(board(shot(0, narration="89 元，比咖啡店坐一下午还便宜。")))
        self.assertFalse(validator.blocking(f), f"误报：{f}")

    def test_price_not_in_facts_blocks(self):
        f = validator.validate(board(shot(0, narration="只要 199 元。")))
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any("不一致" in x["problem"] for x in f))

    def test_price_without_any_fact_price_blocks(self):
        f = validator.validate(board(shot(0, narration="只要 199 元。"), facts=[{"id": "f1", "text": "无价格描述"}]))
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any("没有任何价格依据" in x["problem"] for x in f))

    def test_yuan_symbol_and_rmb_prefix_both_parsed(self):
        self.assertIn(89.0, validator._extract_prices("售价 ¥89"))
        self.assertIn(89.0, validator._extract_prices("售价￥89"))
        self.assertIn(89.0, validator._extract_prices("售价 89.0 元"))


class TestPromoPeriod(unittest.TestCase):
    def test_promo_without_period_warns_not_blocks(self):
        f = validator.validate(board(shot(0, caption="限时 89 元")))
        self.assertIn("warn", levels(f))
        self.assertFalse(validator.blocking(f), "促销缺活动期是提醒，不是拦截")

    def test_promo_word_false_positive_excluded(self):
        """「今日推荐 / 今日精选」不是促销承诺，不应报缺活动期。"""
        f = validator.validate(board(shot(0, caption="今日推荐：一把能塞进后备箱的椅子")))
        promos = [x for x in f if "促销词" in x["problem"]]
        self.assertEqual(promos, [])

    def test_measure_decimals_are_not_mistaken_for_dates(self):
        """「重量 2.1 公斤」里的 2.1 不是活动期。

        旧正则 `\\d{1,2}[./-]\\d{1,2}` 会把它当日期，于是 facts 永远被判定为
        「已有活动期」，促销词缺日期的提醒从不触发 —— 典型假阴性，已修。
        """
        facts = [{"id": "f1", "text": "售价 89 元，重量 2.1 公斤，承重 150 公斤。"}]
        f = validator.validate(board(shot(0, caption="限时 89 元"), facts=facts))
        self.assertIn("warn", levels(f), "度量小数被误判成活动期，促销提醒被吞掉")

    def test_real_date_in_facts_satisfies_period(self):
        facts = [{"id": "f1", "text": "售价 89 元，活动截至 12月11日。"}]
        f = validator.validate(board(shot(0, caption="限时 89 元"), facts=facts))
        self.assertEqual([x for x in f if "促销词" in x["problem"]], [])


class TestDurationAndStructure(unittest.TestCase):
    def test_too_short_shot_blocks(self):
        f = validator.validate(board(shot(0, duration=0.3)))
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any("过短" in x["problem"] for x in f))

    def test_too_long_shot_warns(self):
        f = validator.validate(board(shot(0, duration=18)))
        self.assertIn("warn", levels(f))
        self.assertFalse(validator.blocking(f))

    def test_empty_board_blocks(self):
        f = validator.validate({"facts": [], "shots": []})
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any(x["where"] == "整片" for x in f))

    def test_findings_deduplicated(self):
        f = validator.validate(board(shot(0, caption="最好最好最好")))
        keys = [f"{x['where']}|{x['problem']}" for x in f]
        self.assertEqual(len(keys), len(set(keys)))


class TestPriceCardConditions(unittest.TestCase):
    def test_price_card_missing_coupon_condition_blocks(self):
        facts = [{"id": "f1", "text": "券后 59 元，需领取 20 元店铺券"}]
        s = shot(0, type="priceCard", params={"items": [{"name": "露营椅"}]})
        f = validator.validate(board(s, facts=facts))
        self.assertTrue(validator.blocking(f))
        self.assertTrue(any("券后条件" in x["problem"] for x in f))


class TestNormalize(unittest.TestCase):
    def test_missing_start_is_chained(self):
        shots = validator.normalize_shots([{"seq": 0, "duration": 2}, {"seq": 1, "duration": 3}])
        self.assertEqual([s["start"] for s in shots], [0.0, 2.0])

    def test_zero_duration_floored(self):
        shots = validator.normalize_shots([{"seq": 0, "duration": 0}])
        self.assertGreaterEqual(shots[0]["duration"], 0.1)


if __name__ == "__main__":
    unittest.main()


class TestTimeBudget(unittest.TestCase):
    def test_long_video_warns(self):
        f = validator.validate(board(*[shot(i, duration=8.0, start=i * 8.0, caption="稳") for i in range(5)]))
        self.assertTrue(any("总时长" in x["problem"] for x in f), f"应提示总时长，实际：{f}")

    def test_very_long_video_blocks(self):
        f = validator.validate(board(*[shot(i, duration=9.0, start=i * 9.0, caption="稳") for i in range(7)]))
        self.assertTrue(validator.blocking(f), f"63s 应拦截，实际：{f}")

    def test_shot_label_matches_position(self):
        """镜号必须等于位置，不能因 seq 已 1-based 而错位成「镜2」对应第 1 镜。"""
        f = validator.validate(board(shot(0, caption="全网最好用")))
        self.assertTrue(f[0]["where"].startswith("镜1"), f[0]["where"])


class TestSpecTermsNotExtremeWords(unittest.TestCase):
    """参数口径不是排他性宣称：曾把「最大音量实测 4 小时」拦成极限词。"""

    def test_max_volume_not_blocked(self):
        f = validator.validate(board(shot(0, narration="中等音量实测 7 小时，最大音量 4 小时。")))
        self.assertFalse(validator.blocking(f), f"误报：{f}")

    def test_max_payload_not_blocked(self):
        f = validator.validate(board(shot(0, caption="最大承重 150 公斤")))
        self.assertFalse(validator.blocking(f), f"误报：{f}")

    def test_max_discount_still_blocked(self):
        f = validator.validate(board(shot(0, narration="最大优惠给到你")))
        self.assertTrue(validator.blocking(f), "「最大优惠」是排他宣称，应拦截")


class TestUrgencyWords(unittest.TestCase):
    def test_hand_slow_no_warns_missing_window(self):
        f = validator.validate(board(shot(0, narration="1688 平台 129 元，库存 36 件，手慢无。")))
        self.assertTrue(any("促销" in x["problem"] for x in f), f"应提示缺活动期：{f}")
