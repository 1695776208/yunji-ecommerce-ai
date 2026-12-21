"""Excel 商品一键导入：解析 → 清洗 → 映射 → 落库。

设计原则（都是踩过的坑）：
1. **不编造**：表里没有的字段（库存、类目、详情、SKU）绝不凭空生成，缺失就留空并如实上报。
2. **不丢数据**：无法映射到固定列的原始字段，统一进 `extra` JSON 留档。
3. **`-` 是占位符不是值**：1688 导出用 `-` 表示空，直接入库会把占位符写进商品库。
4. **文本型数字**：导出的价格/销量是文本且保留尾零（`7.20`），必须显式转型。
5. **幂等**：按外部唯一键（1688 产品ID）判重，重复导入不会建出重复商品。

字段映射基于真实的 1688「以图搜货」插件导出表（A1:Q4，17 列）验证，
同时对标准商品后台导出的常见列名做了别名兼容。
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 1688 导出里表示「没有值」的占位符
PLACEHOLDERS = {"", "-", "--", "---", "无", "暂无", "n/a", "na", "null", "none", "/"}

# 内部字段 → 可接受的表头别名（按优先级排列；命中即止）
HEADER_ALIASES: dict[str, list[str]] = {
    "title": ["标题", "商品标题", "产品标题", "商品名称", "产品名称", "title"],
    "external_id": ["产品ID", "商品ID", "产品id", "商品id", "offerid", "offer id"],
    "source_url": ["产品链接", "商品链接", "链接", "货源链接"],
    "image_url": ["图片链接", "主图", "商品图片", "产品图片", "图片", "主图链接"],
    "cost": ["价格", "批发价", "拿货价", "单价", "成本价", "price"],
    "stock": ["库存", "库存数量", "可售库存"],
    "sales": ["月销件数", "月销量", "月销", "销量"],
    "supplier": ["店铺名称", "供应商", "店铺", "供应商名称"],
    "category": ["类目", "分类", "产品类目", "商品类目"],
    "description": ["详情", "商品详情", "详情描述", "描述"],
}

# 必填：缺任何一个都无法建品
REQUIRED_FIELDS = ("title", "cost")

# 无法映射到固定列时，原样留档到 extra 的列（保持原始写法）
EXTRA_KEEP = [
    "是否包邮",
    "销售额",
    "起批量",
    "起批量运费",
    "累计销售件数",
    "复购率",
    "48h发货率",
    "最早上架时间",
    "最新更新时间",
    "店铺资质",
]

# 严格全匹配：只接受「纯数字」，避免从模糊文案里抽出一个错误的数字
_STRICT_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


class ImportError_(Exception):
    """导入失败：消息面向用户，可直接展示。"""


@dataclass
class ParsedRow:
    """一行清洗后的商品数据。"""

    row_no: int  # Excel 中的真实行号（表头是第 1 行）
    title: str = ""
    external_id: str = ""
    source_url: str = ""
    image_url: str = ""
    cost: float = 0.0
    stock: int | None = None  # None = 表里没有库存列，绝不默认成 0 冒充
    sales: int = 0
    supplier: str = ""
    category: str = ""
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def dedup_key(self) -> str:
        """判重键：优先外部唯一键；没有则退化为「链接 / 标题」。"""
        if self.external_id:
            return f"ext:{self.external_id}"
        if self.source_url:
            return f"url:{self.source_url}"
        return f"title:{self.title}"


@dataclass
class ParsedSheet:
    sheet_name: str
    headers: list[str]
    mapping: dict[str, str]  # 内部字段 → 实际表头名
    unmapped: list[str]  # 表里有、但没映射上的列名
    rows: list[ParsedRow]
    missing_required: list[str]
    warnings: list[str]


# ---------- 清洗工具 ----------
def clean_text(value: Any) -> str:
    """任意值 → 去空白文本；占位符与 None 统一返回空串。"""
    if value is None:
        return ""
    text = str(value).strip()
    # 导出里常见全角空格与不间断空格
    text = text.replace("\u3000", " ").replace("\xa0", " ").strip()
    return "" if text.lower() in PLACEHOLDERS else text


def parse_number(value: Any) -> float | None:
    """文本数字 → float。无法解析返回 None（调用方决定是否报错）。

    支持：`8.05` `7.20` `¥12.5` `1,234.5` `12.5元`。
    **拒绝**：`1万+`（模糊文案）、`运费2.5元起`（含数字但语义不是数值）、
    `8.05-9.00`（区间价，不能替你挑一个）。
    原因：早期版本用「搜索第一个数字」的做法，会把 `1万+` 解析成 1.0，
    价格列一旦出现这种值就会把商品价格错写成 1 元。
    """
    text = clean_text(value)
    if not text:
        return None
    text = text.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
    text = text.replace("元", "").replace(" ", "").strip()
    if not _STRICT_NUM_RE.match(text):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_int(value: Any) -> int | None:
    number = parse_number(value)
    return None if number is None else int(round(number))


def normalize_header(value: Any) -> str:
    """表头归一化：去空白、统一小写，便于别名匹配。"""
    text = clean_text(value)
    return re.sub(r"\s+", "", text).lower()


# ---------- 解析 ----------
def _build_mapping(headers: list[str]) -> tuple[dict[str, str], list[str]]:
    """表头 → 内部字段映射。返回 (映射, 未映射列)。"""
    normalized = {normalize_header(h): h for h in headers if clean_text(h)}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for field_name, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            key = re.sub(r"\s+", "", alias).lower()
            if key in normalized:
                original = normalized[key]
                if original in used:
                    continue
                mapping[field_name] = original
                used.add(original)
                break
    unmapped = [h for h in headers if clean_text(h) and h not in used]
    return mapping, unmapped


def _pick(record: dict[str, Any], mapping: dict[str, str], field_name: str) -> Any:
    header = mapping.get(field_name)
    return record.get(header) if header else None


def parse_workbook(raw: bytes, sheet_name: str | None = None) -> ParsedSheet:
    """解析 xlsx 字节流，返回清洗后的行。

    只读模式 + data_only：读公式计算后的值，不改原文件。
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ImportError_("服务端缺少 openpyxl，请先 pip install openpyxl") from exc

    try:
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ImportError_(
            f"无法读取该文件，请确认是 .xlsx 格式（.xls 旧格式请先另存为 .xlsx）：{exc}"[:200]
        ) from exc

    try:
        if sheet_name and sheet_name in book.sheetnames:
            sheet = book[sheet_name]
        else:
            sheet = book[book.sheetnames[0]]

        all_rows = list(sheet.iter_rows(values_only=True))
        if not all_rows:
            raise ImportError_("表格是空的，没有任何内容")

        # 表头固定取第 1 行（1688 导出无合并单元格、无多级表头、无样式区分，只能按行号）
        headers = [clean_text(c) for c in all_rows[0]]
        if not any(headers):
            raise ImportError_("第 1 行没有表头，请确认表头在第 1 行")

        mapping, unmapped = _build_mapping(headers)
        missing = [f for f in REQUIRED_FIELDS if f not in mapping]

        name_map = {
            "title": "标题", "cost": "价格", "external_id": "产品ID",
            "source_url": "产品链接", "image_url": "图片链接", "stock": "库存",
            "sales": "月销件数", "supplier": "店铺名称", "category": "类目",
            "description": "详情",
        }
        missing_required = [name_map.get(f, f) for f in missing]

        warnings: list[str] = []
        rows: list[ParsedRow] = []
        seen_keys: dict[str, int] = {}

        for offset, raw_row in enumerate(all_rows[1:], start=2):
            record = {headers[i]: (raw_row[i] if i < len(raw_row) else None) for i in range(len(headers))}
            # 整行为空则跳过（尾部空白行）
            if not any(clean_text(v) for v in record.values()):
                continue

            row = ParsedRow(row_no=offset)
            row.title = clean_text(_pick(record, mapping, "title"))
            row.external_id = clean_text(_pick(record, mapping, "external_id"))
            row.source_url = clean_text(_pick(record, mapping, "source_url"))
            row.image_url = clean_text(_pick(record, mapping, "image_url"))
            row.supplier = clean_text(_pick(record, mapping, "supplier"))
            row.category = clean_text(_pick(record, mapping, "category"))
            row.description = clean_text(_pick(record, mapping, "description"))

            cost = parse_number(_pick(record, mapping, "cost"))
            if cost is None:
                raw_cost = clean_text(_pick(record, mapping, "cost"))
                if not mapping.get("cost"):
                    row.problems.append("缺少价格列")
                elif not raw_cost:
                    row.problems.append("价格为空")
                else:
                    row.problems.append(f"价格「{raw_cost}」无法解析为数字（区间价/模糊文案需手动填写）")
            else:
                row.cost = cost

            row.stock = parse_int(_pick(record, mapping, "stock"))
            row.sales = parse_int(_pick(record, mapping, "sales")) or 0

            # 留档：保留原始写法，不做换算
            for header in EXTRA_KEEP:
                if header in record:
                    value = clean_text(record[header])
                    if value:
                        row.extra[header] = value

            if not row.title:
                row.problems.append("标题为空")
            if not row.external_id and not row.source_url:
                row.problems.append("既无产品ID也无链接，重复导入时无法判重")

            key = row.dedup_key
            if key in seen_keys:
                row.problems.append(f"与第 {seen_keys[key]} 行重复（同一商品）")
            else:
                seen_keys[key] = offset

            rows.append(row)

        if not rows:
            raise ImportError_("只有表头，没有可导入的商品数据行")
        if missing_required:
            warnings.append(
                "缺少必需列：" + "、".join(missing_required) + f"；当前表头：{'、'.join(h for h in headers if h)}"
            )
        for field_name in ("stock", "category", "description"):
            if field_name not in mapping:
                warnings.append(f"表中没有「{name_map[field_name]}」列，导入后该字段为空，需手动补齐")

        return ParsedSheet(
            sheet_name=sheet.title,
            headers=[h for h in headers if h],
            mapping=mapping,
            unmapped=unmapped,
            rows=rows,
            missing_required=missing_required,
            warnings=warnings,
        )
    finally:
        book.close()


# ---------- 图片落地 ----------
async def download_image(
    url: str,
    upload_dir: Path,
    timeout: float = 20.0,
    referer: str = "https://detail.1688.com/",
) -> tuple[str, str]:
    """把远程主图下载到本地 uploads。

    返回 (本地URL, 说明)。失败时返回 ('', 原因)，由调用方决定是否保留远程链接。
    图床普遍校验 Referer：1688 的 alicdn、拼多多的 pddpic 都要带对应来源，
    否则 403 或返回占位图，所以 referer 由调用方按平台传入。
    """
    import httpx
    from PIL import Image

    if not url.lower().startswith(("http://", "https://")):
        return "", "不是 http(s) 链接"

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(
                url,
                headers={
                    "Referer": referer,
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
                    ),
                },
            )
            resp.raise_for_status()
            raw = resp.content
    except Exception as exc:  # noqa: BLE001
        return "", f"下载失败：{str(exc)[:80]}"

    if not raw:
        return "", "下载到的是空文件"
    if len(raw) > 10 * 1024 * 1024:
        return "", f"图片 {len(raw) / 1024 / 1024:.1f}MB 超过 10MB 上限"

    # 服务端真实解码：能解码才算图片，防止拿到错误页 HTML
    try:
        probe = Image.open(BytesIO(raw))
        probe.load()
        fmt = (probe.format or "").lower()
    except Exception as exc:  # noqa: BLE001
        return "", f"不是可识别的图片：{str(exc)[:60]}"

    ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif", "bmp": ".bmp"}.get(fmt, ".jpg")
    name = f"{uuid.uuid4().hex[:16]}{ext}"
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / name).write_bytes(raw)
    return f"/uploads/{name}", ""


def new_batch_id() -> str:
    return f"imp-{uuid.uuid4().hex[:12]}"


def dump_extra(extra: dict[str, Any]) -> str:
    return json.dumps(extra, ensure_ascii=False) if extra else ""
