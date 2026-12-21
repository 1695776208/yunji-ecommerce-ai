"""Excel 导入的解析与清洗测试。

样本直接照抄用户那份 1688 导出的真实结构（17 列 / 表头在第 1 行 / 全文本单元格 / `-` 占位符），
避免用理想化数据把真实脏数据问题盖住。
"""
from __future__ import annotations

import unittest
from io import BytesIO

from openpyxl import Workbook

from app.services import excel_import as imp

# 用户那份 1688「以图搜货」导出的真实表头，顺序一致
HEADERS = [
    "标题", "产品ID", "产品链接", "图片链接", "价格", "是否包邮", "销售额",
    "起批量", "起批量运费", "月销件数", "累计销售件数", "复购率", "48h发货率",
    "最早上架时间", "最新更新时间", "店铺名称", "店铺资质",
]

# 前 3 行照抄真实值（含 `-` 占位符、文本型数字、`1万+` 文案、文本型日期）
ROWS = [
    [
        "智能保温杯大容量男士女高档泡茶杯不锈钢便携刻字商务礼品水杯子", "990275673306",
        "https://detail.1688.com/offer/990275673306.html?fromkv=cbuPcPlugin:imageSearchDrawerCard",
        "https://cbu01.alicdn.com/O1CN01gvxCi81C9uRUfnSnR_!!2681180039-0-cib.jpg",
        "8.05", "不包邮", "9000+", "1", "运费2.5元起", "1142", "15574", "-", "-",
        "2025-10-29 13:40:20", "2025-12-23 17:36:39", "浙江星航家居科技有限公司", "-",
    ],
    [
        "316不锈钢智能测温保温杯男女便携高颜值马卡龙色系可替换电池杯", "1078745774274",
        "https://detail.1688.com/offer/1078745774274.html?fromkv=cbuPcPlugin:imageSearchDrawerCard",
        "https://cbu01.alicdn.com/O1CN012PlqZsoOgAD1chua_!!2222942919534-0-cib.jpg",
        "7.20", "包邮", "1万+", "1", "-", "1971", "2395", "-", "-",
        "2026-08-31 16:20:34", "2026-11-08 13:56:47", "永康市翊曦杯业有限公司", "-",
    ],
    [
        "304不锈钢智能温显保温杯500ml*1测温小容量便携带显示茶水分离", "624831165659",
        "https://detail.1688.com/offer/624831165659.html?fromkv=cbuPcPlugin:imageSearchDrawerCard",
        "https://cbu01.alicdn.com/O1CN01PPLUQ91ezwhP8hQk4_!!2049233943-0-cib.jpg",
        "12.59", "包邮", "1万+", "1", "-", "1537", "66282", "-", "-",
        "2020-08-11 20:59:07", "2026-12-02 00:50:46", "浙江天诺工贸有限公司", "源头工厂",
    ],
]


def make_xlsx(headers=HEADERS, rows=ROWS, sheet_name="Sheet1") -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


class TestClean(unittest.TestCase):
    def test_placeholder_becomes_empty(self):
        # 1688 用 `-` 表示空；直接入库会把占位符写进商品库
        for value in ["-", "--", "无", "N/A", "  ", None, "\u3000"]:
            self.assertEqual(imp.clean_text(value), "", f"未处理：{value!r}")

    def test_keeps_real_text(self):
        self.assertEqual(imp.clean_text("  保温杯  "), "保温杯")

    def test_parse_number_variants(self):
        self.assertEqual(imp.parse_number("8.05"), 8.05)
        self.assertEqual(imp.parse_number("7.20"), 7.2)  # 文本型数字保留尾零
        self.assertEqual(imp.parse_number("¥12.5"), 12.5)
        self.assertEqual(imp.parse_number("1,234.5"), 1234.5)
        self.assertEqual(imp.parse_number("12.5元"), 12.5)

    def test_parse_number_rejects_fuzzy_text(self):
        # `1万+` 是模糊文案，不能当成精确数字
        self.assertIsNone(imp.parse_number("1万+"))
        self.assertIsNone(imp.parse_number("运费2.5元起"))  # 含数字但语义不是数值
        self.assertIsNone(imp.parse_number("-"))


class TestParseWorkbook(unittest.TestCase):
    def setUp(self):
        self.sheet = imp.parse_workbook(make_xlsx())

    def test_maps_all_core_fields(self):
        self.assertEqual(self.sheet.mapping["title"], "标题")
        self.assertEqual(self.sheet.mapping["external_id"], "产品ID")
        self.assertEqual(self.sheet.mapping["source_url"], "产品链接")
        self.assertEqual(self.sheet.mapping["image_url"], "图片链接")
        self.assertEqual(self.sheet.mapping["cost"], "价格")
        self.assertEqual(self.sheet.mapping["sales"], "月销件数")
        self.assertEqual(self.sheet.mapping["supplier"], "店铺名称")
        self.assertEqual(self.sheet.missing_required, [])

    def test_row_count_and_numbers(self):
        self.assertEqual(len(self.sheet.rows), 3)
        self.assertEqual([r.row_no for r in self.sheet.rows], [2, 3, 4])
        self.assertEqual([r.cost for r in self.sheet.rows], [8.05, 7.2, 12.59])
        self.assertEqual([r.sales for r in self.sheet.rows], [1142, 1971, 1537])

    def test_placeholder_never_reaches_row(self):
        # 复购率 / 48h发货率整列都是 `-`，不能进 extra
        for row in self.sheet.rows:
            self.assertNotIn("复购率", row.extra)
            self.assertNotIn("48h发货率", row.extra)

    def test_extra_keeps_original_wording(self):
        first = self.sheet.rows[0]
        self.assertEqual(first.extra["销售额"], "9000+")  # 保留原文案，不换算
        self.assertEqual(first.extra["起批量运费"], "运费2.5元起")
        self.assertEqual(first.extra["最早上架时间"], "2025-10-29 13:40:20")
        # 第 2 行起批量运费是 `-`，不应出现
        self.assertNotIn("起批量运费", self.sheet.rows[1].extra)

    def test_stock_is_none_not_zero(self):
        # 表里没有库存列：必须是 None（未知），不能默认成 0 冒充
        for row in self.sheet.rows:
            self.assertIsNone(row.stock)

    def test_warns_about_absent_columns(self):
        joined = " ".join(self.sheet.warnings)
        self.assertIn("库存", joined)
        self.assertIn("类目", joined)
        self.assertIn("详情", joined)

    def test_dedup_key_uses_external_id(self):
        self.assertEqual(self.sheet.rows[0].dedup_key, "ext:990275673306")

    def test_unmapped_columns_reported(self):
        # 是否包邮等列没有固定字段承接，应被如实列出而不是悄悄丢掉
        self.assertIn("是否包邮", self.sheet.unmapped)


class TestParseEdgeCases(unittest.TestCase):
    def test_duplicate_rows_flagged(self):
        rows = [ROWS[0], ROWS[0]]
        sheet = imp.parse_workbook(make_xlsx(rows=rows))
        self.assertIn("重复", sheet.rows[1].problems[0])

    def test_missing_required_column(self):
        headers = [h for h in HEADERS if h != "价格"]
        rows = [[v for i, v in enumerate(r) if i != 4] for r in ROWS]
        sheet = imp.parse_workbook(make_xlsx(headers=headers, rows=rows))
        self.assertIn("价格", sheet.missing_required)

    def test_header_only_raises(self):
        with self.assertRaises(imp.ImportError_):
            imp.parse_workbook(make_xlsx(rows=[]))

    def test_empty_file_raises(self):
        with self.assertRaises(imp.ImportError_):
            imp.parse_workbook(make_xlsx(headers=[], rows=[]))

    def test_not_a_workbook_raises(self):
        with self.assertRaises(imp.ImportError_):
            imp.parse_workbook(b"this is definitely not an xlsx")

    def test_trailing_blank_rows_ignored(self):
        rows = [ROWS[0], [None] * len(HEADERS), [""] * len(HEADERS)]
        sheet = imp.parse_workbook(make_xlsx(rows=rows))
        self.assertEqual(len(sheet.rows), 1)

    def test_stock_column_used_when_present(self):
        headers = HEADERS + ["库存"]
        rows = [r + ["120"] for r in ROWS]
        sheet = imp.parse_workbook(make_xlsx(headers=headers, rows=rows))
        self.assertEqual([r.stock for r in sheet.rows], [120, 120, 120])
        self.assertNotIn("库存", " ".join(sheet.warnings))

    def test_unparsable_price_marks_problem(self):
        rows = [list(ROWS[0])]
        rows[0][4] = "面议"
        sheet = imp.parse_workbook(make_xlsx(rows=rows))
        self.assertTrue(any("价格" in p for p in sheet.rows[0].problems))


if __name__ == "__main__":
    unittest.main()
