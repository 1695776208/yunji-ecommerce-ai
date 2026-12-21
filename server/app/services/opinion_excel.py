"""评论 Excel 解析：把上传的 xlsx 变成可导入的评论条目。

纪律与 `opinion.py` 一致：
1. 只解析真实存在的单元格内容，解析不出来的行如实计数，不补不编。
2. 表头靠别名映射，不靠列顺序；多出来的列如实列为「忽略列」，不报错也不猜。
3. 缺「评论内容」列直接拒绝并把实际表头回给用户，不做模糊猜测。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO

MAX_CONTENT_LEN = 500
MIN_CONTENT_LEN = 4

# 表头别名：左边是内部字段，右边是可能出现的写法（全部小写比较）
ALIASES: dict[str, tuple[str, ...]] = {
    "content": ("评论内容", "评价内容", "内容", "评论", "评价", "买家评论", "评论正文", "content", "comment"),
    "nickname": ("昵称", "用户昵称", "买家昵称", "买家", "用户", "用户名", "nickname", "user"),
    "rating": ("评分", "星级", "打分", "分数", "评分(1-5)", "评分（1-5）", "rating", "score", "star"),
    "product": ("商品名称", "商品", "宝贝", "宝贝名称", "产品名称", "产品", "product", "title", "goods"),
    "spec": ("规格", "款式", "型号", "尺码", "spec"),
    "created": ("评论时间", "评价时间", "时间", "日期", "下单时间", "created", "date", "time"),
    "channel": ("来源渠道", "渠道", "来源", "平台", "channel", "source"),
    "remark": ("备注", "说明", "remark", "note"),
}

# 解析出来但不参与情感判定的列：如实告诉用户被忽略了
IGNORED_FIELDS = ("spec", "created", "channel", "remark")


class OpinionExcelError(Exception):
    """解析失败：消息直接面向用户。"""


@dataclass
class ParsedOpinion:
    row_no: int
    nickname: str = ""
    rating: int = 0
    content: str = ""
    product_name: str = ""


@dataclass
class ParsedOpinionSheet:
    sheet_name: str
    headers: list[str] = field(default_factory=list)
    mapping: dict[str, str] = field(default_factory=dict)
    ignored: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    total_rows: int = 0
    blank_rows: int = 0
    skipped: int = 0
    items: list[ParsedOpinion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _clean(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return re.sub(r"\s+", " ", str(value).replace("\u3000", " ")).strip()


def _effective_len(text: str) -> int:
    return len(re.sub(r"[^\w\u4e00-\u9fff]", "", text or ""))


def parse_rating(value) -> int:
    """评分容错：数字、文本「3分」「5星」「4.0」都能读；读不出返回 0（表示未评分）。"""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        n = int(round(float(value)))
        return n if 1 <= n <= 5 else 0
    s = _clean(value)
    if not s:
        return 0
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", s)
    if m:
        n = int(round(float(m.group(1))))
        return n if 1 <= n <= 5 else 0
    m = re.search(r"[1-5]", s)
    return int(m.group(0)) if m else 0


def build_mapping(headers: list[str]) -> tuple[dict[str, str], list[str], list[str]]:
    """返回 (字段→原始表头, 被忽略的已知列, 完全不认识的列)。"""
    normalized = {h: _clean(h).lower() for h in headers}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field_name, names in ALIASES.items():
        for alias in names:
            hit = next((h for h, low in normalized.items() if low == alias.lower() and h not in used), None)
            if hit:
                mapping[field_name] = hit
                used.add(hit)
                break
    unknown = [h for h in headers if _clean(h) and h not in used]
    ignored = [mapping[f] for f in IGNORED_FIELDS if f in mapping]
    return mapping, ignored, unknown


def parse_workbook(raw: bytes) -> ParsedOpinionSheet:
    """解析 xlsx 字节流。表头固定取第 1 行。"""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise OpinionExcelError("服务端缺少 openpyxl，请先 pip install openpyxl") from exc

    try:
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise OpinionExcelError(
            f"无法读取该文件，请确认是 .xlsx 格式（.xls 旧格式或 .csv 请先在 Excel 里另存为 .xlsx）：{exc}"[:200]
        ) from exc

    try:
        sheet = book[book.sheetnames[0]]
        all_rows = list(sheet.iter_rows(values_only=True))
    finally:
        book.close()

    if not all_rows:
        raise OpinionExcelError("表格是空的，没有任何内容")

    headers = [_clean(c) for c in all_rows[0]]
    if not any(headers):
        raise OpinionExcelError("第 1 行没有表头，请确认表头在第 1 行")

    mapping, ignored, unknown = build_mapping(headers)
    if "content" not in mapping:
        raise OpinionExcelError(
            "没找到「评论内容」列。表头需要包含：评论内容 / 评价内容 / 内容 / 评论 之一；"
            f"当前第 1 行表头是：{'、'.join(h for h in headers if h) or '（空）'}"
        )

    result = ParsedOpinionSheet(
        sheet_name=sheet.title,
        headers=[h for h in headers if h],
        mapping=mapping,
        ignored=ignored,
        unknown=unknown,
    )

    def pick(record: dict, field_name: str):
        header = mapping.get(field_name)
        return record.get(header) if header else None

    for offset, raw_row in enumerate(all_rows[1:], start=2):
        record = {headers[i]: (raw_row[i] if i < len(raw_row) else None) for i in range(len(headers))}
        if not any(_clean(v) for v in record.values()):
            result.blank_rows += 1
            continue
        result.total_rows += 1

        content = _clean(pick(record, "content"))[:MAX_CONTENT_LEN]
        if _effective_len(content) < MIN_CONTENT_LEN:
            result.skipped += 1
            continue

        result.items.append(
            ParsedOpinion(
                row_no=offset,
                nickname=_clean(pick(record, "nickname"))[:64],
                rating=parse_rating(pick(record, "rating")),
                content=content,
                product_name=_clean(pick(record, "product"))[:255],
            )
        )

    if not result.items:
        result.warnings.append("没有解析出任何可用评论：请检查「评论内容」列是否为空，或内容是否都少于 4 个字")
    if result.ignored:
        result.warnings.append("已忽略不参与分析的列：" + "、".join(result.ignored))
    if result.unknown:
        result.warnings.append("未识别的列（不影响导入）：" + "、".join(result.unknown))
    return result


TEMPLATE_HEADERS = ["昵称", "评分", "评论内容", "商品名称", "规格", "评论时间", "来源渠道", "备注"]
TEMPLATE_ROWS = [
    ["小***鱼", 5, "保温效果很好，早上灌的热水到下午还是烫的", "316 不锈钢保温杯 500ml", "银色 500ml", "2026-11-02", "拼多多", ""],
    ["用户7***21", 2, "包装破损严重，盒子都压扁了", "便携折叠露营椅 户外轻量座椅", "灰色", "2026-11-05", "小红书", ""],
]


def build_template() -> bytes:
    """生成一份带表头和两行示例的空白模板，供运营下载后填真实评论。"""
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "评论明细"
    sheet.append(TEMPLATE_HEADERS)
    for row in TEMPLATE_ROWS:
        sheet.append(row)
    for col, width in zip("ABCDEFGH", (14, 8, 46, 28, 14, 13, 12, 20)):
        sheet.column_dimensions[col].width = width
    sheet.freeze_panes = "A2"
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()
