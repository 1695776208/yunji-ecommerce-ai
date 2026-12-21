"""情感基线：词典 + 否定翻转（零依赖）。

不做「假装是 AI」的事：这里只做规则基线的正/负/中三分类，
负向样本由上层再走 LLM 复核（对齐 PRD「负向再人工/模型复核」）。

扫描方式：从左到右、最长词优先、命中即消费该片段。
不能用「逐字查表」——词表里有多字词（破损 / 色差 / 失望），
逐字永远匹配不到；也不能对每个词各扫一遍——「不好」会被同时算成
「不好」（负）和「好」（正），正负抵消成中性。
"""
from __future__ import annotations

POSITIVE = {
    "好", "喜欢", "满意", "不错", "棒", "赞", "快", "划算", "便宜", "值",
    "推荐", "回购", "惊喜", "漂亮", "实用", "给力", "优秀", "舒服",
    "耐用", "精致", "靠谱", "及时", "惊喜",
}
NEGATIVE = {
    "差", "烂", "慢", "贵", "假", "退", "骗", "失望", "垃圾", "坑",
    "破损", "色差", "难用", "不好", "投诉", "退款", "瑕疵", "异味", "翻车",
    "漏发", "少发", "描述不符", "质量差", "太慢",
}
NEGATORS = {"不", "没", "无", "别", "未", "非", "毫无"}

# 最长优先：保证「不好」先被消费，不会再被拆出「好」
_WORDS: list[tuple[str, str]] = sorted(
    [(w, "pos") for w in POSITIVE] + [(w, "neg") for w in NEGATIVE],
    key=lambda x: -len(x[0]),
)


def classify(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return "中性"
    pos = neg = 0
    i = 0
    n = len(text)
    while i < n:
        hit = None
        for word, kind in _WORDS:
            if text.startswith(word, i):
                hit = (word, kind)
                break
        if hit is None:
            i += 1
            continue
        word, kind = hit
        prev = text[max(0, i - 2) : i]
        negated = any(neg_word in prev for neg_word in NEGATORS)
        if kind == "pos":
            if negated:
                neg += 1
            else:
                pos += 1
        else:
            if negated:
                pos += 1
            else:
                neg += 1
        i += len(word)
    if neg > pos:
        return "负向"
    if pos > neg:
        return "正向"
    return "中性"
