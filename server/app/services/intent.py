"""客服意图分流：把「查数据」「查政策」「闲聊寒暄」和「查知识」分开。

之前所有问题都塞进 RAG，导致「还有货嘛」这种纯数据问题也被拿去和文案素材比向量，
必然召回一条不相关的种草笔记去答。这里先把意图判出来：

- stock / price / spec：答案在 products 表里，直接 SQL，不走向量
- logistics / aftersale：有固定服务政策，政策事实交给大模型组织语言
- social：问候、致谢、结束语。这类问题走知识库必然召回垃圾片段，必须先拦住
- knowledge：卖点、材质、评测、对比，才走 RAG

纯函数，规则显式，可单测。
"""
from __future__ import annotations

import re

# 意图关键词表：按优先级从上到下匹配
INTENT_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "stock",
        (
            "还有货", "有货吗", "有货么", "有没有货", "库存", "缺货", "备货", "补货",
            "还剩", "剩多少", "卖完", "断货", "现货", "有吗", "有嘛", "还能买",
        ),
    ),
    (
        "price",
        ("多少钱", "什么价", "价格", "几块", "几元", "报价", "优惠", "便宜点", "券后"),
    ),
    (
        "spec",
        ("多重", "重量", "尺寸", "多大", "多高", "多长", "容量", "材质", "参数", "承重", "规格"),
    ),
    (
        "logistics",
        ("物流", "快递", "发货", "几天到", "什么时候发", "单号", "到货", "签收", "运费",
         "订单", "查单", "哪一单", "到哪了", "派送", "揽收"),
    ),
    (
        "aftersale",
        ("退款", "退货", "换货", "售后", "保修", "坏了", "质量问题", "发票", "开票"),
    ),
]

# 明确要「知识型」回答的信号：出现这些词，即使同时含数据词也优先走 RAG
KNOWLEDGE_HINTS = (
    "区别", "对比", "哪个好", "怎么选", "为什么", "原理", "测评", "值不值",
    "推荐", "适合", "怎么样", "好用吗", "效果", "材质区别", "哪个更",
)

# 寒暄语：命中后如果剩下没有实际内容，就判定为 social
SOCIAL_WORDS = (
    "你好", "您好", "在吗", "在么", "在不在", "有人吗", "哈喽", "hello", "hi",
    "早上好", "中午好", "下午好", "晚上好", "谢谢", "多谢", "感谢", "辛苦",
    "好的", "好滴", "嗯嗯", "拜拜", "再见", "你是谁", "你谁", "你是哪位", "你能做什么", "你能干什么",
    "怎么用", "介绍一下你", "人工", "转人工",
)

# 找商品时要从问句里剥掉的噪声词：不剥会把「还有货吗」的二元组算进分母，
# 导致「露营椅还有货吗」这种最典型的问法反而匹配不上商品。
QUESTION_NOISE = (
    "还有货吗", "还有货", "有货吗", "有货么", "有没有货", "有没有", "有没有呀",
    "什么时候", "多少钱", "价格", "库存", "规格", "尺寸", "容量", "材质",
    "请问", "麻烦", "我想", "想问", "问下", "问一下", "帮我", "帮忙", "一下",
    "这个", "那个", "你们", "我们", "看看", "看下", "几个", "几件", "多少",
    "能买", "可以", "现货", "发货", "包邮",
    "吗", "呢", "的", "了", "呀", "啊", "吧", "嘛", "么", "哦", "嘛",
)


def _content_of(question: str) -> str:
    """剥掉标点与问句噪声词，留下真正可能是商品名的部分。"""
    s = re.sub(r"[^\w\u4e00-\u9fff]", "", question or "")
    for w in sorted(QUESTION_NOISE, key=len, reverse=True):
        s = s.replace(w, "")
    return s


def detect(question: str) -> str:
    """返回 stock / price / spec / logistics / aftersale / social / knowledge。"""
    q = (question or "").strip()
    if not q:
        return "knowledge"

    # 1. 纯寒暄：先拦住，否则「你好」会被拿去和种草笔记比向量
    compact = re.sub(r"[\s,，。！!？?~～.、…]+", "", q).lower()
    social_hits = [w for w in SOCIAL_WORDS if w in compact]
    if social_hits:
        residue = compact
        for w in social_hits:
            residue = residue.replace(w, "")
        if len(residue) <= 3:
            return "social"

    # 2. 领域意图
    hit_knowledge = any(h in q for h in KNOWLEDGE_HINTS)
    for intent, words in INTENT_RULES:
        if any(w in q for w in words):
            # 「保温杯和 316 有什么区别」这类既含 spec 又含对比词 → 归知识型
            if hit_knowledge and intent in ("spec", "price"):
                return "knowledge"
            return intent
    return "knowledge"


def product_tokens(title: str) -> set[str]:
    """从商品标题提取用于匹配的二元组，去掉型号/单位类噪声。"""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]", "", title or "")
    cleaned = re.sub(r"\d+(ml|g|kg|cm|l)?", "", cleaned, flags=re.I)
    if len(cleaned) < 2:
        return set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度。中文没有分词器，用子串比二元组交集稳得多：

    「露营椅能承重」的二元组有 6 个，命中 2 个 → 覆盖率只有 33% 会被误杀；
    但它和「便携折叠露营椅」的最长公共子串是「露营椅」三个字，语义上已经确认了。
    """
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _clean_title(title: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]", "", title or "")
    return re.sub(r"\d+(ml|g|kg|cm|l)?", "", cleaned, flags=re.I)


def rank_products(question: str, products: list[tuple[str, str]], limit: int = 3) -> list[tuple[str, str, float]]:
    """给候选商品打分，返回 [(id, title, score)]，按分数降序。

    判据：问句内容部分与商品名的最长公共子串长度。
      - 内容长度 ≥3 时要求命中 ≥3 个字，否则可能出现「这个」之类 2 字巧合误匹配
      - 分数 = 命中占比 × 100 + 命中长度，占比高的排前面
    """
    content = _content_of(question or "")
    if len(content) < 2:
        return []
    need = 3 if len(content) >= 3 else 2

    scored: list[tuple[str, str, float]] = []
    for pid, title in products:
        cleaned = _clean_title(title)
        if not cleaned:
            continue
        hit = _lcs_len(content, cleaned)
        if hit < need:
            continue
        scored.append((pid, title, round(hit / len(content) * 100 + hit, 2)))

    scored.sort(key=lambda x: -x[2])
    return scored[:limit]


def match_product(question: str, products: list[tuple[str, str]]) -> tuple[str, str] | None:
    """在问题里找商品，返回命中的 (id, title)。"""
    ranked = rank_products(question, products, limit=1)
    return (ranked[0][0], ranked[0][1]) if ranked else None


def needs_product_context(intent: str) -> bool:
    """这些意图必须知道是哪件商品，否则答不了。"""
    return intent in ("stock", "price", "spec")
