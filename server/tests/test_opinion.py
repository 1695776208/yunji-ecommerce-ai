"""评论导入与舆情判定单测：解析、情感规则、幂等、统计。

用 SQLite 内存库，不依赖本机 MySQL。
"""
from __future__ import annotations

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, OpinionItem, Product, Review
from app.services import opinion


class OpinionParseTest(unittest.TestCase):
    def test_plain_lines(self):
        items, skipped = opinion.parse_text("保温杯保温效果很好\n物流太慢了，包装也破损")
        self.assertEqual(len(items), 2)
        self.assertEqual(skipped, 0)
        self.assertEqual(items[0]["content"], "保温杯保温效果很好")
        self.assertEqual(items[0]["rating"], 0)

    def test_pipe_format(self):
        items, _ = opinion.parse_text("张三｜5｜保温杯保温效果很好")
        self.assertEqual(items[0]["nickname"], "张三")
        self.assertEqual(items[0]["rating"], 5)
        self.assertEqual(items[0]["content"], "保温杯保温效果很好")

    def test_rating_prefix(self):
        items, _ = opinion.parse_text("2分 包装破损严重")
        self.assertEqual(items[0]["rating"], 2)
        self.assertEqual(items[0]["content"], "包装破损严重")

    def test_leading_marks_removed(self):
        items, _ = opinion.parse_text("1. 质量不错\n② 物流很快\n- 包装一般")
        self.assertEqual([i["content"] for i in items], ["质量不错", "物流很快", "包装一般"])

    def test_too_short_is_skipped_not_guessed(self):
        items, skipped = opinion.parse_text("好\n不错\n包装破损严重")
        self.assertEqual(len(items), 1)
        self.assertEqual(skipped, 2)

    def test_blank_lines_ignored(self):
        items, skipped = opinion.parse_text("\n\n  \n质量很好\n")
        self.assertEqual(len(items), 1)
        self.assertEqual(skipped, 0)


class OpinionJudgeTest(unittest.TestCase):
    def test_low_star_overrides_positive_text(self):
        """1~2 星一律负向：词典说「不错」也不能推翻买家的明确态度。"""
        self.assertEqual(opinion.judge("东西还不错", 1), "负向")
        self.assertEqual(opinion.judge("东西还不错", 2), "负向")

    def test_high_star_lifts_neutral_text(self):
        self.assertEqual(opinion.judge("收到了", 5), "正向")
        self.assertEqual(opinion.judge("收到了", 4), "正向")

    def test_dictionary_still_decides_without_rating(self):
        self.assertEqual(opinion.judge("包装破损严重"), "负向")
        self.assertEqual(opinion.judge("质量很好很满意"), "正向")

    def test_high_star_does_not_hide_negative_text(self):
        """5 星但文本在骂，仍然判负向：星级只兜底，不掩盖文本。"""
        self.assertEqual(opinion.judge("包装破损严重", 5), "负向")


class OpinionImportTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Product(id="p-1", title="316不锈钢保温杯", stock=10, price=89, cost=45))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_import_text_persists_and_counts(self):
        res = opinion.import_text(self.db, "保温效果很好\n包装破损严重", "p-1", "b1")
        self.db.commit()
        self.assertEqual(res["imported"], 2)
        s = opinion.stats(self.db)
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["counts"]["负向"], 1)
        self.assertEqual(s["byProduct"][0]["title"], "316不锈钢保温杯")

    def test_import_is_idempotent(self):
        opinion.import_text(self.db, "保温效果很好", "p-1", "b1")
        self.db.commit()
        res = opinion.import_text(self.db, "保温效果很好", "p-1", "b2")
        self.db.commit()
        self.assertEqual(res["imported"], 0)
        self.assertEqual(res["duplicated"], 1)
        self.assertEqual(opinion.stats(self.db)["total"], 1)

    def test_same_text_different_product_is_distinct(self):
        opinion.import_text(self.db, "保温效果很好", "p-1", "b1")
        self.db.commit()
        res = opinion.import_text(self.db, "保温效果很好", "", "b2")
        self.db.commit()
        self.assertEqual(res["imported"], 1)

    def test_duplicate_within_one_paste(self):
        res = opinion.import_text(self.db, "保温效果很好\n保温效果很好", "p-1", "b1")
        self.db.commit()
        self.assertEqual(res["imported"], 1)
        self.assertEqual(res["duplicated"], 1)

    def test_import_reviews_binds_order_and_skips_reimport(self):
        self.db.add(
            Review(id="rv-1", product_id="p-1", client_id="c1", nickname="张三", rating=2,
                   content="包装破损严重", order_id="o-1")
        )
        self.db.add(
            Review(id="rv-2", product_id="p-1", client_id="c2", nickname="李四", rating=5,
                   content="保温效果很好", order_id="o-2")
        )
        self.db.commit()
        res = opinion.import_reviews(self.db, "", "b1")
        self.db.commit()
        self.assertEqual(res["imported"], 2)
        rows = self.db.query(OpinionItem).order_by(OpinionItem.id.asc()).all()
        self.assertEqual({r.source for r in rows}, {"小程序评价"})
        self.assertEqual({r.sentiment for r in rows}, {"负向", "正向"})

        again = opinion.import_reviews(self.db, "", "b2")
        self.db.commit()
        self.assertEqual(again["imported"], 0)
        self.assertEqual(self.db.query(OpinionItem).count(), 2)

    def test_stats_filter_by_product(self):
        opinion.import_text(self.db, "保温效果很好", "p-1", "b1")
        opinion.import_text(self.db, "包装破损严重", "", "b2")
        self.db.commit()
        self.assertEqual(opinion.stats(self.db, "p-1")["total"], 1)
        self.assertEqual(opinion.stats(self.db)["total"], 2)

    def test_negative_rate(self):
        opinion.import_text(self.db, "包装破损严重\n质量很好很满意\n一般般吧", "p-1", "b1")
        self.db.commit()
        s = opinion.stats(self.db)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["counts"]["负向"], 1)
        self.assertAlmostEqual(s["negativeRate"], round(1 / 3, 3))

    def test_clear_by_batch(self):
        opinion.import_text(self.db, "保温效果很好", "p-1", "b1")
        opinion.import_text(self.db, "包装破损严重", "p-1", "b2")
        self.db.commit()
        self.assertEqual(opinion.clear(self.db, "b1"), 1)
        self.db.commit()
        self.assertEqual(opinion.stats(self.db)["total"], 1)

    def test_import_platform_leads_and_platform_tag(self):
        from app.models import AcquisitionLead

        self.db.add(
            AcquisitionLead(
                id="ld-dy-1",
                platform="douyin",
                product_id="p-1",
                product_title="316不锈钢保温杯",
                customer_name="抖音买家",
                comment_text="保温效果真不错，装咖啡完全不串味",
            )
        )
        self.db.add(
            AcquisitionLead(
                id="ld-xhs-1",
                platform="xiaohongshu",
                product_id="p-1",
                product_title="316不锈钢保温杯",
                customer_name="小红书买家",
                comment_text="包装破损严重，杯盖都有划痕了",
            )
        )
        self.db.commit()

        res_dy = opinion.import_platform_leads(self.db, platform="douyin", batch="b-dy")
        self.db.commit()
        self.assertEqual(res_dy["imported"], 1)
        self.assertEqual(res_dy["source"], "抖音评论")

        res_all = opinion.import_platform_leads(self.db, platform="all", batch="b-all")
        self.db.commit()
        self.assertEqual(res_all["imported"], 1)
        self.assertEqual(res_all["duplicated"], 1)

        res_paste = opinion.import_text(self.db, "发货速度很快质量满意", "p-1", "b-ks", platform="kuaishou")
        self.db.commit()
        self.assertEqual(res_paste["imported"], 1)
        self.assertEqual(res_paste["source"], "快手评论")

        sources = {s["source"] for s in opinion.stats(self.db)["bySource"]}
        self.assertEqual(sources, {"抖音评论", "小红书评论", "快手评论"})


if __name__ == "__main__":
    unittest.main()
