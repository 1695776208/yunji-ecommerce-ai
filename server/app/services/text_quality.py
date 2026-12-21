"""判断「粘进来的一段文字」里到底有没有可检索的正文。

背景：小红书 App 分享按钮复制出来的是这样一串（实测原文）：

    5 【Mark🤎｜存一些实用又貌美的保温杯 - 一只呆呆萍 | 小红书 - 你的生活兴趣社区】
    😆 r8iJoqLqkXLOBlV 😆 https://www.xiaohongshu.com/discovery/item/6ac3499c...

它由「点赞数 + 平台拼接的页面标题 + 分享口令 + 链接」组成，**没有笔记正文**。
这类内容入库后状态显示「已索引」，但向量里只有标题那几个字，检索任何问题
都命中不了，表现为「入库成功，但搜索永远是 0 条」。

所以入库前先把这些噪声剥掉，剩下正文太短就明确拒绝，并说清该粘贴什么，
而不是存一条永远不会被检索到的空壳素材。
"""
from __future__ import annotations

import re

# 少于此字数视为「没有正文」：一条真实笔记正文远不止这么点，
# 而剥离后的分享文案通常只剩 0–5 个字。
MIN_BODY_CHARS = 20

_URL_RE = re.compile(r"https?://\S+", re.I)
_BRACKET_RE = re.compile(r"【[^】]*】")
_EMOJI_RE = re.compile("[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\ufe0f\u200d]")
# 分享口令是一串 8 位以上、同时含大写字母和数字的随机串（如 r8iJoqLqkXLOBlV）。
# 加上「含大写 + 含数字」两个约束，避免误删 beautiful 这类正常英文单词。
_ASCII_TOKEN_RE = re.compile(
    r"(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{8,}"
)
_LEAD_NUM_RE = re.compile(r"^\s*\d{1,6}\s*")
_BLANK_RUN_RE = re.compile(r"[ \t\u3000]+")
_NEWLINE_RUN_RE = re.compile(r"\n{3,}")
_WORD_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

# 只有标题和链接时，给用户的提示必须能直接照做
REJECT_LINK_ONLY = (
    "这段内容只有标题和分享链接，没有笔记正文，入库后检索不到任何东西。"
    "请在小红书里点「复制文案」（或长按正文选择复制），把笔记正文一起粘贴进来。"
)
REJECT_TOO_SHORT = "正文太短（少于此 20 字），入库后也检索不到，请补充完整内容。"


def has_link(raw: str) -> bool:
    return bool(_URL_RE.search(raw or ""))


def strip_share_noise(raw: str) -> str:
    """剥掉链接、平台标题、emoji、分享口令、开头点赞数，返回剩余正文。"""
    s = raw or ""
    s = _URL_RE.sub(" ", s)
    s = _BRACKET_RE.sub(" ", s)
    s = _EMOJI_RE.sub(" ", s)
    s = _ASCII_TOKEN_RE.sub(" ", s)
    s = _LEAD_NUM_RE.sub("", s)
    s = _BLANK_RUN_RE.sub(" ", s)
    s = _NEWLINE_RUN_RE.sub("\n\n", s)
    return s.strip()


def body_chars(s: str) -> int:
    """有效字数：只算汉字、字母、数字，标点和空白不计。"""
    return len(_WORD_RE.findall(s or ""))


def assess(raw: str) -> tuple[bool, str, str]:
    """返回 (是否可用, 不可用时给用户看的原因, 清洗后应当入库的正文)。"""
    text = (raw or "").strip()
    if not text:
        return False, "内容为空", ""

    cleaned = strip_share_noise(text)
    n = body_chars(cleaned)

    if has_link(text):
        # 含链接：一定要剥完还剩足够正文，否则就是「只有标题和链接」
        if n < MIN_BODY_CHARS:
            return False, REJECT_LINK_ONLY, cleaned
        return True, "", cleaned

    # 不含链接：用户手打的文案，允许短一些，但空壳一律不收
    if n < MIN_BODY_CHARS:
        return False, REJECT_TOO_SHORT, cleaned
    return True, "", text
