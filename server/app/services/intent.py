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
    "好的", "好滴", "嗯嗯", "拜拜", "再见", "你是谁", "你谁", "你是哪位",
    "你能做什么", "你能干什么", "能干什么", "你能干嘛", "能干啥", "可以干什么",
    "能帮我做什么", "能帮我干什么", "有什么功能", "怎么用", "介绍一下你", "人工", "转人工",
)

# 常见口语词 → 商品标题词干映射（解决「椅子」匹配「便携折叠露营椅 户外轻量座椅」等口语问法）
PRODUCT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "露营椅": ("露营椅", "折叠椅", "座椅", "椅"),
    "折叠椅": ("折叠椅", "露营椅", "座椅"),
    "椅子": ("露营椅", "座椅", "椅"),
    "座椅": ("座椅", "露营椅"),
    "凳子": ("露营椅", "座椅", "椅"),
    "保温杯": ("不锈钢保温杯", "保温杯"),
    "水杯": ("不锈钢保温杯", "保温杯", "水杯"),
    "杯子": ("不锈钢保温杯", "保温杯", "水杯"),
    "午睡枕": ("午睡枕", "睡枕"),
    "趴睡枕": ("午睡枕", "睡枕"),
    "乳胶枕": ("乳胶枕",),
    "枕头": ("午睡枕", "乳胶枕", "枕头", "枕"),
    "双肩包": ("双肩通勤包", "双肩包", "通勤包"),
    "通勤包": ("双肩通勤包", "通勤包", "双肩包"),
    "背包": ("双肩通勤包", "双肩包", "通勤包"),
    "书包": ("双肩通勤包", "双肩包", "通勤包"),
    "包包": ("双肩通勤包", "通勤包", "双肩包"),
    "袖套": ("防晒袖套", "袖套"),
    "防晒袖": ("防晒袖套", "袖套"),
    "切菜神器": ("切菜神器", "切菜"),
    "切菜": ("切菜神器", "切菜"),
    "饮水机": ("宠物自动饮水机", "饮水机"),
    "餐具": ("硅胶餐具", "餐具"),
    "棉服": ("棉服", "棉衣", "棉袄"),
    "棉袄": ("棉服", "棉衣", "棉袄"),
    "棉衣": ("棉衣", "棉服", "棉袄"),
    "保暖内衣": ("保暖套装", "保暖内衣", "热皮"),
    "手套": ("手套",),
    "袜子": ("袜子", "中筒袜"),
    "床单": ("床单", "被单", "牛奶绒"),
    "拖鞋": ("棉拖鞋", "拖鞋"),
}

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


def detect_all(question: str) -> list[str]:
    """检测问句中同时命中的全部领域意图（支持一问多答 / 多跳问询）。"""
    q = (question or "").strip()
    if not q:
        return []
    hits: list[str] = []
    for intent_name, words in INTENT_RULES:
        if any(w in q for w in words):
            hits.append(intent_name)
    if any(h in q for h in KNOWLEDGE_HINTS) and "knowledge" not in hits:
        hits.append("knowledge")
    return hits


def rank_products(question: str, products: list[tuple[str, str]], limit: int = 3) -> list[tuple[str, str, float]]:
    """给候选商品打分，返回 [(id, title, score)]，按分数降序（同分保留输入顺序）。

    判据：
    1) 问句内容部分与商品名的最长公共子串（LCS）；
    2) 口语同义词/词干命中（如「椅子」→「便携折叠露营椅 户外轻量座椅」、「背包」→「大容量双肩通勤包」）。
    """
    raw_q = re.sub(r"[^\w\u4e00-\u9fff]", "", question or "")
    content = _content_of(question or "")

    # 提取问句里命中的口语同义词（按词长降序优先具体词）
    syn_stems: list[tuple[str, tuple[str, ...]]] = []
    for key in sorted(PRODUCT_SYNONYMS.keys(), key=len, reverse=True):
        if key in raw_q or key in content:
            syn_stems.append((key, PRODUCT_SYNONYMS[key]))

    if len(content) < 2 and not syn_stems:
        return []
    need = 3 if len(content) >= 3 else 2

    scored: list[tuple[str, str, float, int]] = []
    for idx, (pid, title) in enumerate(products):
        cleaned = _clean_title(title)
        if not cleaned:
            continue
        score = 0.0
        if len(content) >= 2:
            hit = _lcs_len(content, cleaned)
            if hit >= need:
                score = max(score, round(hit / len(content) * 100 + hit, 2))
        for key, stems in syn_stems:
            for stem in stems:
                if stem in cleaned:
                    syn_score = 92.0 + len(stem) * 3.0 + len(key) * 1.5
                    score = max(score, syn_score)
                    break
        if score > 0:
            scored.append((pid, title, round(score, 2), idx))

    scored.sort(key=lambda x: (-x[2], x[3]))
    return [(pid, title, sc) for pid, title, sc, _ in scored[:limit]]


def match_product(question: str, products: list[tuple[str, str]]) -> tuple[str, str] | None:
    """在问题里找商品，返回命中的 (id, title)。"""
    ranked = rank_products(question, products, limit=1)
    return (ranked[0][0], ranked[0][1]) if ranked else None


def match_products_multi(
    question: str,
    products: list[tuple[str, str]],
    limit: int = 3,
) -> list[tuple[str, str]]:
    """支持多商品/多跳问句（如「保温杯和椅子分别还有多少货」），返回全部显式提及的去重商品。"""
    q = (question or "").strip()
    if not q:
        return []
    clauses = [
        c.strip()
        for c in re.split(r"[，,。！？?!；;、\n]|以及|还有|顺便|另外|加上|和|跟|与", q)
        if c.strip()
    ]
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for clause in clauses:
        m = match_product(clause, products)
        if m and m[0] not in seen:
            seen.add(m[0])
            found.append(m)
            if len(found) >= limit:
                return found
    if not found:
        m = match_product(q, products)
        if m:
            found.append(m)
    return found


def needs_product_context(intent: str) -> bool:
    """这些意图必须知道是哪件商品，否则答不了。"""
    return intent in ("stock", "price", "spec")


# ---------------- 三级漏斗混合路由（L0 规则 → L1 本地 INT8 ONNX → L2 置信度门控） ----------------

_SOCIAL_EXACT = {
    "你好", "您好", "在吗", "在么", "在不在", "有人吗", "哈喽", "hello", "hi",
    "谢谢", "多谢", "感谢", "辛苦了", "辛苦啦", "拜拜", "再见", "转人工", "人工客服",
}
_NEGATION_TRAP_WORDS = ("不是", "不要", "不用", "别", "并非", "没说", "不只是", "不止", "不想", "不关心")
_ORDER_CANCEL_HINTS = ("取消", "撤回", "撤销", "作废", "关掉", "不想要", "拍错")
_ORDER_ADDR_HINTS = ("改地址", "改一下地址", "换地址", "收货地址", "收件人", "手机号", "新小区", "电话写错")


def _extract_order_action_signals(question: str) -> tuple[bool, bool]:
    q = (question or "").strip()
    wants_addr = any(w in q for w in _ORDER_ADDR_HINTS)
    wants_cancel = any(w in q for w in _ORDER_CANCEL_HINTS)
    return wants_addr, wants_cancel


def detect_hybrid(
    question: str,
    *,
    prev_context: str = "",
    confidence_threshold: float | None = None,
) -> dict[str, object]:
    """混合意图路由：保留 L0 确定性规则，长尾/否定/隐式/多轮省略交由本地 INT8 ONNX。

    返回值包含：
    - `intent`: 最终给下游使用的标准意图（stock/price/spec/logistics/aftersale/social/knowledge）
    - `rawLabel`: 路由器原始标签（额外含 order_action）
    - `source`: l0_rule | l1_onnx | rule_fallback | l2_low_conf_rule
    - `confidence`: 校准后置信度（0~1）
    - `latencyMs`: 路由耗时（毫秒）
    - `wantsAddrHint` / `wantsCancelHint`: 若识别为 order_action，辅助下游打开改地址/取消卡分支
    """
    q = (question or "").strip()
    if not q:
        return {
            "intent": "knowledge",
            "rawLabel": "knowledge",
            "source": "l0_rule",
            "confidence": 1.0,
            "latencyMs": 0.0,
            "wantsAddrHint": False,
            "wantsCancelHint": False,
        }

    # L0：极简寒暄 / 明确转人工 / 精确单号查物流 → <1ms 毫秒直出
    compact = re.sub(r"[\s,，。！!？?~～.、…]+", "", q).lower()
    if compact in _SOCIAL_EXACT:
        return {
            "intent": "social",
            "rawLabel": "social",
            "source": "l0_rule",
            "confidence": 1.0,
            "latencyMs": 0.0,
            "wantsAddrHint": False,
            "wantsCancelHint": False,
        }

    rule_intent = detect(q)
    has_negation_trap = any(w in q for w in _NEGATION_TRAP_WORDS)
    has_explicit_rule_hit = rule_intent != "knowledge" or any(h in q for h in KNOWLEDGE_HINTS)

    # 非否定陷阱且非短省略追问且规则命中非常明确时，先查 ONNX 是否启用：
    # 若仅是短促高确定单查（无否定词），L0 直接秒过；若含否定/隐式/规则未命中则一定过 L1 ONNX！
    short_ellipsis = bool(prev_context.strip()) and len(q) <= 14
    if has_explicit_rule_hit and not has_negation_trap and not short_ellipsis and rule_intent in ("stock", "price", "spec", "logistics", "aftersale", "social"):
        # 若只是「有吗/有嘛」等宽泛词，还是让 ONNX 复核一次更稳
        ambiguous_stock = rule_intent == "stock" and any(w in q for w in ("有吗", "有嘛")) and not any(w in q for w in ("货", "库存", "现货", "剩"))
        if not ambiguous_stock:
            wa, wc = _extract_order_action_signals(q)
            return {
                "intent": rule_intent,
                "rawLabel": "order_action" if (wa or wc) else rule_intent,
                "source": "l0_rule",
                "confidence": 0.99,
                "latencyMs": 0.0,
                "wantsAddrHint": wa,
                "wantsCancelHint": wc,
            }

    # L1：本地 INT8 ONNX 推理（温度缩放置信度校准）
    try:
        from app.config import settings
        from app.services import onnx_router

        thr = float(confidence_threshold if confidence_threshold is not None else getattr(settings, "INTENT_ROUTER_CONFIDENCE_THRESHOLD", 0.72))
        pred = onnx_router.predict_customer(q, prev_context=prev_context)
    except Exception:  # noqa: BLE001
        pred = None
        thr = 0.72

    if not pred:
        wa, wc = _extract_order_action_signals(q)
        return {
            "intent": rule_intent,
            "rawLabel": rule_intent,
            "source": "rule_fallback",
            "confidence": 0.5,
            "latencyMs": 0.0,
            "wantsAddrHint": wa,
            "wantsCancelHint": wc,
        }

    raw_lb = str(pred.get("label") or "knowledge")
    conf = float(pred.get("confidence") or 0.0)
    lat = float(pred.get("latency_ms") or 0.0)

    if conf < thr:
        wa, wc = _extract_order_action_signals(q)
        return {
            "intent": rule_intent,
            "rawLabel": raw_lb,
            "source": "l2_low_conf_rule",
            "confidence": conf,
            "latencyMs": lat,
            "wantsAddrHint": wa,
            "wantsCancelHint": wc,
            "top2": pred.get("top2", []),
        }

    wa, wc = _extract_order_action_signals(q)
    mapped_intent = raw_lb
    if raw_lb == "order_action":
        if not (wa or wc):
            # 没有明确取消词时，默认倾向改地址/核单提示
            if any(w in q for w in ("换", "改", "错", "小区", "电话", "号", "名字", "地址")):
                wa = True
            else:
                wc = True
        mapped_intent = "logistics"

    return {
        "intent": mapped_intent,
        "rawLabel": raw_lb,
        "source": "l1_onnx",
        "confidence": conf,
        "latencyMs": lat,
        "wantsAddrHint": wa,
        "wantsCancelHint": wc,
        "modelFile": pred.get("model_file", ""),
        "top2": pred.get("top2", []),
    }
