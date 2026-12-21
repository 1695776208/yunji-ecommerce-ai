"""热度分自动估算的规则。

热度分是 0–10 的内容质量参考（列表排序用），不参与检索相关性。
关键约束：确定性（同输入同输出）、有上下界、有正文就不会是 0
——0 专指「没有正文 / 从未评分」，和「内容较少」必须区分开。
"""
import unittest

from app.services import asset_score
from app.services.asset_score import effective_chars, estimate

SHORT = "大家的第一个保温杯是什么样的呀 每天告诉自己，要多喝水哦 更要好好爱自己！"
RICH = (
    "保温杯选 316 内胆，容量 500ml，重量 320g，保温 12 小时，"
    "早上 95℃ 的热水下午还有 61℃，杯口口径 4.5cm。"
)
LISTED = """露营椅怎么挑：
1. 承重看静态标注，通常 120kg
2. 实际使用留三成余量
3. 重量 2kg 以下才适合背着走
4. 收纳长度 60cm 以内塞得进后备箱"""


class Bounds(unittest.TestCase):
    def test_empty_body_scores_zero(self):
        self.assertEqual(estimate(""), 0.0)
        self.assertEqual(estimate("   \n  "), 0.0)

    def test_short_body_is_not_zero(self):
        """有正文就不能是 0：0 一旦同时表示「内容少」和「没评分」，就分不清了。"""
        self.assertGreater(estimate(SHORT), 0)
        self.assertGreaterEqual(estimate("一句话"), asset_score._SCORE_MIN)

    def test_never_exceeds_ceiling(self):
        huge = "承重 120kg，重量 2kg，容量 500ml，保温 12 小时。\n" * 60
        self.assertLessEqual(estimate(huge), 10.0)

    def test_one_decimal_place(self):
        for text in (SHORT, RICH, LISTED):
            s = estimate(text)
            self.assertEqual(round(s, 1), s, f"{s} 应保留一位小数")


class Monotonicity(unittest.TestCase):
    def test_longer_body_scores_higher(self):
        a = estimate("保温杯好用。" * 3)
        b = estimate("保温杯好用。" * 12)
        c = estimate("保温杯好用。" * 40)
        self.assertLess(a, b)
        self.assertLess(b, c)

    def test_parameters_raise_score(self):
        plain = "这款保温杯内胆好，保温久，杯口大，洗起来方便，适合通勤和办公室用。"
        params = "这款保温杯 316 内胆，容量 500ml，保温 12 小时，重量 320g，杯口 4.5cm。"
        self.assertGreater(estimate(params), estimate(plain))

    def test_structure_raises_score(self):
        prose = "承重看标注实际留余量重量两公斤以下收纳六十厘米以内塞得进后备箱说的就是这些"
        self.assertGreater(estimate(LISTED), estimate(prose))


class Determinism(unittest.TestCase):
    def test_same_input_same_output(self):
        self.assertEqual(estimate(RICH, "保温杯测评"), estimate(RICH, "保温杯测评"))

    def test_does_not_depend_on_cwd_or_time(self):
        first = estimate(LISTED, "露营椅怎么挑")
        second = estimate(LISTED, "露营椅怎么挑")
        self.assertEqual(first, second)


class TitleBonus(unittest.TestCase):
    def test_auto_truncated_title_gets_no_bonus(self):
        # 系统按正文前 24 字截出来的标题，说明作者没写标题
        derived = LISTED.strip()[: asset_score._TITLE_AUTO_LEN]
        self.assertEqual(
            estimate(LISTED, derived), estimate(LISTED, ""), "自动截断的标题不该加分"
        )

    def test_real_title_gets_bonus(self):
        self.assertGreater(estimate(LISTED, "露营椅怎么挑｜承重与收纳"), estimate(LISTED, ""))


class EffectiveChars(unittest.TestCase):
    def test_punctuation_not_counted(self):
        self.assertEqual(effective_chars("保温杯，好用！"), 5)

    def test_mixed_latin_counted_per_char(self):
        self.assertEqual(effective_chars("容量 500ml"), 7)  # 容量(2) + 500ml(5)


if __name__ == "__main__":
    unittest.main()
