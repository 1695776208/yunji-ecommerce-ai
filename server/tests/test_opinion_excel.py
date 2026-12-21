"""评论 Excel 解析与导入单测。

样本覆盖真实脏数据：整行空、过短内容、评分写成文本、缺评分、重复行、商品名缺失与简称。
用 SQLite 内存库，不依赖本机 MySQL。
"""
from __future__ import annotations

import unittest
from io import BytesIO

from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, OpinionItem, Product
from app.services import opinion, opinion_excel


def make_xlsx(headers, rows, sheet_name="Sheet1") -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


HEADERS = ["序号", "昵称", "评分", "评论内容", "商品名称", "规格", "评论时间", "来源渠道", "备注"]


class ParseRatingTest(unittest.TestCase):
    def test_number(self):
        self.assertEqual(opinion_excel.parse_rating(5), 5)
        self.assertEqual(opinion_excel.parse_rating(2.0), 2)

    def test_text_with_unit(self):
        self.assertEqual(opinion_excel.parse_rating("3分"), 3)
        self.assertEqual(opinion_excel.parse_rating("5星"), 5)

    def test_blank_and_out_of_range(self):
        self.assertEqual(opinion_excel.parse_rating(None), 0)
        self.assertEqual(opinion_excel.parse_rating(""), 0)
        self.assertEqual(opinion_excel.parse_rating(9), 0)

    def test_bool_is_not_rating(self):
        self.assertEqual(opinion_excel.parse_rating(True), 0)


class MappingTest(unittest.TestCase):
    def test_aliases_and_ignored(self):
        mapping, ignored, unknown = opinion_excel.build_mapping(HEADERS)
        self.assertEqual(mapping["content"], "评论内容")
        self.assertEqual(mapping["nickname"], "昵称")
        self.assertEqual(mapping["rating"], "评分")
        self.assertEqual(mapping["product"], "商品名称")
        self.assertIn("规格", ignored)
        self.assertIn("评论时间", ignored)
        self.assertIn("备注", ignored)
        self.assertEqual(unknown, ["序号"])

    def test_alternative_header_names(self):
        mapping, _, _ = opinion_excel.build_mapping(["买家", "星级", "评价内容", "宝贝"])
        self.assertEqual(mapping["nickname"], "买家")
        self.assertEqual(mapping["rating"], "星级")
        self.assertEqual(mapping["content"], "评价内容")
        self.assertEqual(mapping["product"], "宝贝")

    def test_column_order_does_not_matter(self):
        mapping, _, _ = opinion_excel.build_mapping(["评论内容", "评分", "昵称"])
        self.assertEqual(mapping["content"], "评论内容")


class ParseWorkbookTest(unittest.TestCase):
    def test_basic_parse(self):
        raw = make_xlsx(
            HEADERS,
            [
                [1, "小***鱼", 5, "保温效果很好，早上灌的热水到下午还是烫的", "316 不锈钢保温杯 500ml", "银色", "2026-11-02", "拼多多", ""],
                [2, "阿***杰", 2, "包装破损严重，盒子都压扁了", "便携折叠露营椅 户外轻量座椅", "灰色", "2026-11-05", "小红书", ""],
            ],
        )
        sheet = opinion_excel.parse_workbook(raw)
        self.assertEqual(sheet.total_rows, 2)
        self.assertEqual(len(sheet.items), 2)
        self.assertEqual(sheet.items[0].rating, 5)
        self.assertEqual(sheet.items[0].nickname, "小***鱼")
        self.assertEqual(sheet.items[1].product_name, "便携折叠露营椅 户外轻量座椅")
        self.assertEqual(sheet.skipped, 0)
        self.assertEqual(sheet.blank_rows, 0)

    def test_blank_and_short_rows_counted_not_guessed(self):
        raw = make_xlsx(
            HEADERS,
            [
                [1, "a", 5, "保温效果很好", "保温杯", "", "", "", ""],
                [None, None, None, None, None, None, None, None, None],
                [2, "b", 5, "好", "保温杯", "", "", "", ""],
                [3, "c", 5, "不错", "保温杯", "", "", "", ""],
            ],
        )
        sheet = opinion_excel.parse_workbook(raw)
        self.assertEqual(sheet.blank_rows, 1)
        self.assertEqual(sheet.total_rows, 3)
        self.assertEqual(sheet.skipped, 2)
        self.assertEqual(len(sheet.items), 1)

    def test_text_rating_and_missing_rating(self):
        raw = make_xlsx(
            HEADERS,
            [
                [1, "a", "3分", "物流太慢了，等了六天才到", "保温杯", "", "", "", ""],
                [2, "b", None, "东西和图片差不多，没什么特别的", "保温杯", "", "", "", ""],
            ],
        )
        sheet = opinion_excel.parse_workbook(raw)
        self.assertEqual(sheet.items[0].rating, 3)
        self.assertEqual(sheet.items[1].rating, 0)

    def test_missing_content_column_is_rejected_with_headers(self):
        raw = make_xlsx(["昵称", "评分", "商品名称"], [["a", 5, "保温杯"]])
        with self.assertRaises(opinion_excel.OpinionExcelError) as ctx:
            opinion_excel.parse_workbook(raw)
        self.assertIn("评论内容", str(ctx.exception))
        self.assertIn("昵称", str(ctx.exception))

    def test_empty_workbook_rejected(self):
        raw = make_xlsx([], [])
        with self.assertRaises(opinion_excel.OpinionExcelError):
            opinion_excel.parse_workbook(raw)

    def test_garbage_bytes_rejected(self):
        with self.assertRaises(opinion_excel.OpinionExcelError):
            opinion_excel.parse_workbook(b"not an xlsx at all")

    def test_template_is_parseable(self):
        sheet = opinion_excel.parse_workbook(opinion_excel.build_template())
        self.assertEqual(sheet.mapping["content"], "评论内容")
        self.assertEqual(len(sheet.items), 2)


class MatchProductTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Product(id="p-002", title="316 不锈钢保温杯 500ml", stock=10, price=45, cost=20))
        self.db.add(Product(id="p-001", title="便携折叠露营椅 户外轻量座椅", stock=5, price=89, cost=40))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_exact(self):
        self.assertEqual(opinion.match_product(self.db, "316 不锈钢保温杯 500ml"), ("p-002", "316 不锈钢保温杯 500ml"))

    def test_short_name_contains(self):
        self.assertEqual(opinion.match_product(self.db, "保温杯")[0], "p-002")

    def test_short_name_prefers_on_sale(self):
        """简称命中多个候选时优先在售商品，而不是标题最长的下架商品。"""
        self.db.add(
            Product(
                id="p-old",
                title="316不锈钢智能测温保温杯男女便携高颜值马卡龙色系可替换电池杯",
                status="下架",
                stock=0,
                price=7.2,
                cost=4,
            )
        )
        self.db.commit()
        self.assertEqual(opinion.match_product(self.db, "保温杯")[0], "p-002")

    def test_unknown_returns_empty(self):
        self.assertEqual(opinion.match_product(self.db, "露营灯 充电款"), ("", ""))

    def test_blank_returns_empty(self):
        self.assertEqual(opinion.match_product(self.db, ""), ("", ""))


class ImportItemsTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add(Product(id="p-002", title="316 不锈钢保温杯 500ml", stock=10, price=45, cost=20))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_import_binds_product_and_sentiment(self):
        res = opinion.import_items(
            self.db,
            [
                {"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "保温杯"},
                {"nickname": "b", "rating": 2, "content": "包装破损严重", "productName": "316 不锈钢保温杯 500ml"},
            ],
            "b1",
        )
        self.db.commit()
        self.assertEqual(res["imported"], 2)
        rows = self.db.query(OpinionItem).all()
        self.assertEqual({r.product_id for r in rows}, {"p-002"})
        self.assertEqual({r.sentiment for r in rows}, {"正向", "负向"})
        self.assertEqual({r.source for r in rows}, {"Excel导入"})

    def test_unknown_product_keeps_raw_name(self):
        opinion.import_items(
            self.db,
            [{"nickname": "a", "rating": 5, "content": "露营灯亮度够用", "productName": "露营灯 充电款"}],
            "b1",
        )
        self.db.commit()
        row = self.db.query(OpinionItem).one()
        self.assertEqual(row.product_id, "")
        self.assertEqual(row.product_title, "露营灯 充电款")

    def test_default_product_fills_blank_name_only(self):
        opinion.import_items(
            self.db,
            [
                {"nickname": "a", "rating": 5, "content": "包装严实没有磕碰", "productName": ""},
                {"nickname": "b", "rating": 5, "content": "露营灯亮度够用", "productName": "露营灯 充电款"},
            ],
            "b1",
            default_product_id="p-002",
        )
        self.db.commit()
        by_content = {r.content: r for r in self.db.query(OpinionItem).all()}
        self.assertEqual(by_content["包装严实没有磕碰"].product_id, "p-002")
        self.assertEqual(by_content["露营灯亮度够用"].product_id, "")

    def test_idempotent_on_reupload(self):
        items = [{"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "保温杯"}]
        opinion.import_items(self.db, items, "b1")
        self.db.commit()
        again = opinion.import_items(self.db, items, "b2")
        self.db.commit()
        self.assertEqual(again["imported"], 0)
        self.assertEqual(again["duplicated"], 1)
        self.assertEqual(self.db.query(OpinionItem).count(), 1)

    def test_same_text_different_product_is_distinct(self):
        opinion.import_items(
            self.db,
            [{"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "保温杯"}],
            "b1",
        )
        self.db.commit()
        res = opinion.import_items(
            self.db,
            [{"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "露营灯 充电款"}],
            "b2",
        )
        self.db.commit()
        self.assertEqual(res["imported"], 1)
        self.assertEqual(self.db.query(OpinionItem).count(), 2)

    def test_duplicate_within_one_file(self):
        items = [
            {"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "保温杯"},
            {"nickname": "a", "rating": 5, "content": "保温效果很好", "productName": "保温杯"},
        ]
        res = opinion.import_items(self.db, items, "b1")
        self.db.commit()
        self.assertEqual(res["imported"], 1)
        self.assertEqual(res["duplicated"], 1)

    def test_too_short_content_dropped(self):
        res = opinion.import_items(
            self.db,
            [{"nickname": "a", "rating": 5, "content": "好", "productName": "保温杯"}],
            "b1",
        )
        self.db.commit()
        self.assertEqual(res["imported"], 0)
        self.assertEqual(self.db.query(OpinionItem).count(), 0)


if __name__ == "__main__":
    unittest.main()
