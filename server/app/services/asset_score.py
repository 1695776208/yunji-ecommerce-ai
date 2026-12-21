"""素材「热度分」的自动估算。

热度分是给**人看的内容质量参考**（0–10，一位小数），用于知识库列表排序，
不参与检索排序——检索的相关性由向量分与关键词覆盖率决定，见 `rag.search`。
所以它是「这条素材本身值不值得优先用」，而不是「和用户问题有多像」。

历史问题：从链接入库的素材 `score` 一直写死 0，列表里和种子的 8.4–9.2 混在一起，
看着像数据坏了，实际是从没算过。这里给出确定性规则，任何人都能照着复算。

规则（四项相加，封顶 10.0）：

1. 正文体量：清洗后的有效字数，分档给分。太短的分享文案装不下可检索的信息。
2. 参数密度：出现「数字 + 单位/量词」（3000mm、95℃、2kg、8 层）的次数。
   知识库里最好用的是带具体数值的描述，纯抒情文案检索价值低。
3. 结构可读性：分点、序号、多段、问答式小标题等，命中的信号数。
   有结构的正文更容易被切成干净的片段。
4. 标题独立：标题不是正文前 24 字的机械截断，说明作者真的写了标题。

下限 1.0：只要有可用正文就不给 0，避免和「从未评分」混为一谈。
"""
from __future__ import annotations

import re

# --- 1. 正文体量分档（有效字数 → 分） -------------------------------------
# 阈值取的是「一段能支撑检索的中文正文」的经验分界，不是拟合出来的参数，
# 调整时只需保证单调递增，测试会守住单调性与上界。
_SIZE_TIERS: list[tuple[int, float]] = [
    (40, 2.5),
    (80, 4.0),
    (160, 5.5),
    (300, 6.5),
]
_SIZE_TOP = 7.0

# --- 2. 参数密度 -----------------------------------------------------------
_UNIT = (
    r"mm|cm|km|m|kg|g|ml|l|L|w|W|kW|V|A|mAh|GB|TB|寸|英寸|℃|度|小时|分钟|秒|天|周|个月|年"
    r"|层|件|档|倍|片|支|双|套|个|袋|%|元|块|斤|克|升|毫升|厘米|毫米|米|公斤"
)
_PARAM_RE = re.compile(rf"\d+(?:\.\d+)?\s*(?:{_UNIT})(?![A-Za-z])")
_PARAM_STEP = 0.3
_PARAM_CAP = 1.5

# --- 3. 结构信号 -----------------------------------------------------------
_LIST_LINE_RE = re.compile(r"^\s*(?:\d+[.、)]|[（(]\d+[)）]|[-•·*]|[①②③④⑤⑥⑦⑧⑨⑩])", re.M)
_ORDINAL_WORDS = ("首先", "其次", "然后", "最后", "第一", "第二", "第三", "一是", "二是", "三是")
_QA_RE = re.compile(r"^\s*(?:Q\d*|问)[:：]|^\s*(?:A\d*|答)[:：]", re.M)
_STRUCT_STEP = 0.5
_STRUCT_CAP = 1.5

# --- 4. 标题独立 -----------------------------------------------------------
_TITLE_BONUS = 0.5
_TITLE_AUTO_LEN = 24  # 与 create_asset 里「标题取正文前 24 字」保持一致

_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_SCORE_MIN = 1.0
_SCORE_MAX = 10.0


def effective_chars(text: str) -> int:
    """有效字符数：中文按字、英文数字按字符，标点与空白不计。"""
    return len(_CHAR_RE.findall(text or ""))


def _size_score(chars: int) -> float:
    for limit, score in _SIZE_TIERS:
        if chars < limit:
            return score
    return _SIZE_TOP


def _param_score(text: str) -> float:
    hits = len(_PARAM_RE.findall(text or ""))
    return min(_PARAM_CAP, hits * _PARAM_STEP)


def _struct_score(text: str) -> float:
    s = text or ""
    signals = 0
    if len(_LIST_LINE_RE.findall(s)) >= 2:  # 至少两行带列表标记才算「分了点」
        signals += 1
    if s.count("\n") >= 2:  # 至少三段
        signals += 1
    if any(w in s for w in _ORDINAL_WORDS):
        signals += 1
    if _QA_RE.search(s):
        signals += 1
    return min(_STRUCT_CAP, signals * _STRUCT_STEP)


def _title_score(title: str, text: str) -> float:
    t = (title or "").strip()
    if not t:
        return 0.0
    # 标题由系统按正文前 24 字截出来，说明作者没写标题，不算加分项
    derived = (text or "").strip()[: _TITLE_AUTO_LEN]
    if derived and t == derived:
        return 0.0
    return _TITLE_BONUS


def estimate(text: str, title: str = "") -> float:
    """按正文估一个 0–10 的热度分（一位小数）。纯函数，同样输入必得同样输出。"""
    body = (text or "").strip()
    if not body:
        return 0.0
    raw = (
        _size_score(effective_chars(body))
        + _param_score(body)
        + _struct_score(body)
        + _title_score(title, body)
    )
    return round(min(_SCORE_MAX, max(_SCORE_MIN, raw)), 1)
