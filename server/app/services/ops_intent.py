"""运营问询意图分流：管理后台问的是「货、钱、风险」，不是顾客那套咨询话术。

与客服 `intent.py` 的区别：
- 客服按「顾客想知道什么」分流（库存/价格/政策/闲聊），答不上就转人工；
- 运营按「老板想查什么」分流（某件商品档案、还有多少货、有多少紧急的、订单、评价），
  答不上就如实说库里没有，不许编。

纯函数、规则显式、可单测。商品定位复用客服那套最长公共子串匹配，避免两套口径。
"""
from __future__ import annotations

import re

from app.services import intent as customer_intent

# 意图优先级从上到下：先命中先算
OPS_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "alerts",
        (
            "紧急", "预警", "缺货", "断货", "补货", "要补", "该补", "缺多少",
            "告急", "风险", "紧张", "安全库存", "能撑", "撑几天", "可售天数",
        ),
    ),
    (
        "orders",
        (
            "订单", "成交", "销售额", "GMV", "gmv", "客单价", "退款", "售后",
            "待发货", "待付款", "已发货", "完成率", "转化",
        ),
    ),
    (
        "reviews",
        ("评价", "评论", "舆情", "差评", "好评", "口碑", "反馈", "负面", "负向", "满意度"),
    ),
    (
        "stock",
        ("库存", "还有多少货", "还有货", "剩多少", "还有多少", "多少件", "现货", "压货", "囤货", "在库"),
    ),
    (
        "overview",
        ("概览", "整体", "全店", "总览", "大盘", "运营情况", "情况怎么样", "概况", "汇总"),
    ),
]

# 明确指向「某一件商品档案」的信号
DETAIL_WORDS = (
    "详细", "详情", "档案", "参数", "规格", "材质", "尺寸", "多重", "重量",
    "容量", "卖点", "介绍", "信息", "什么价", "多少钱", "价格", "成本",
    "毛利", "利润", "供应商", "货源", "来源", "链接", "上架", "在售",
)

# 运营端不该出现的「顾客口吻」：命中就直说本助手不接顾客咨询
CUSTOMER_VOICE = (
    "我要退款", "怎么退货", "帮我改地址", "转人工", "人工客服", "快递到哪",
    "什么时候发货", "给我便宜点", "能便宜吗", "发什么快递", "我买的",
)


# 寒暄 / 身份介绍类：直接秒回能力说明，不强行塞库存预警事实
ABOUT_WORDS = (
    "介绍一下你自己", "介绍一下你", "你是谁", "你谁", "你是哪位", "你是啥", "你叫什么",
    "你能做什么", "你能干什么", "能干什么", "你能干嘛", "能干啥", "干什么用", "可以干什么",
    "能帮我做什么", "能帮我干什么", "你可以做什么", "有什么功能", "有什么用", "怎么用", "你会什么",
    "你好", "您好", "嗨", "在吗",
)

ABOUT_FILLERS = ("请问", "一下", "啊", "呀", "呢", "吧", "哦", "哈", "吗", "嘛", "么", "啦", "喂")

MULTI_HOP_HINTS = ("顺便", "另外", "分别", "同时", "以及", "还有就是", "并且", "顺带", "一并")


def _compact(text: str) -> str:
    return re.sub(r"[\s,，。！!？?~～.、…:：;；]+", "", text or "")


def detect_all(question: str) -> list[str]:
    """返回问句同时命中的全部运营意图，供多跳/多问路由判定。"""
    q = (question or "").strip()
    if not q:
        return []
    hits: list[str] = []
    for kind, words in OPS_RULES:
        if any(w in q for w in words):
            hits.append(kind)
    if any(w in q for w in ("审", "合规", "违禁", "广告法", "极限词", "文案检查")):
        hits.append("audit")
    return hits


def is_multi_hop(question: str, matched_product_count: int = 0) -> bool:
    """判断是否为多意图 / 多商品 / 多子句复合问询，交由 ReAct 多工具 Agent 统筹拆解。"""
    q = (question or "").strip()
    if not q:
        return False
    intents = detect_all(q)
    if len(intents) >= 2:
        return True
    if matched_product_count >= 2:
        return True
    if q.count("？") + q.count("?") >= 2:
        return True
    if any(h in q for h in MULTI_HOP_HINTS) and (len(intents) >= 1 or matched_product_count >= 1):
        return True
    return False


def detect(question: str) -> str:
    """返回 about / product / stock / alerts / orders / reviews / overview / unsupported。"""
    q = (question or "").strip()
    if not q:
        return "overview"
    if any(w in q for w in CUSTOMER_VOICE):
        return "unsupported"
    for kind, words in OPS_RULES:
        if any(w in q for w in words):
            return kind
    compact = _compact(q).lower()
    about_hits = [w for w in ABOUT_WORDS if w in compact]
    if about_hits:
        residue = compact
        for w in sorted(about_hits, key=len, reverse=True):
            residue = residue.replace(w, "")
        for f in ABOUT_FILLERS:
            residue = residue.replace(f, "")
        if len(residue) <= 2:
            return "about"
    return "product"  # 剩下的大多是「XX 怎么样 / XX 的情况」，走商品档案


def match_product(question: str, products: list[tuple[str, str]]) -> tuple[str, str] | None:
    """在问句里找商品：复用客服的最长公共子串 + 同义词匹配，口径只有一套。"""
    return customer_intent.match_product(question, products)


def match_products_multi(
    question: str,
    products: list[tuple[str, str]],
    limit: int = 3,
) -> list[tuple[str, str]]:
    return customer_intent.match_products_multi(question, products, limit=limit)


def wants_detail(question: str) -> bool:
    return any(w in (question or "") for w in DETAIL_WORDS)


def parse_limit(question: str, default: int = 5, cap: int = 20) -> int:
    """「列 10 个」这类显式数量：只在写了数字时生效，否则用默认值。

    提取的是问句里孤立的数字，避免把「316 保温杯」里的型号当成条数。
    """
    q = question or ""
    m = re.search(r"(?:列|看|展示|显示|前|top|TOP)\s*(\d{1,2})\s*(?:个|条|款|项|名)?", q)
    if not m:
        return default
    return max(1, min(int(m.group(1)), cap))


# ---------------- 运营端三级漏斗混合路由（L0 规则 → L1 本地 INT8 ONNX → L2 门控） ----------------

_OPS_NEGATION_WORDS = ("不是", "不要", "不用", "别", "并非", "不止", "不只")


def detect_hybrid(
    question: str,
    *,
    matched_product_count: int = 0,
    prev_context: str = "",
    confidence_threshold: float | None = None,
) -> dict[str, object]:
    """混合运营意图路由：保持纯函数 `detect()` 不变，增强隐式口语/否定陷阱/隐式多跳识别。"""
    q = (question or "").strip()
    if not q:
        return {
            "intent": "overview",
            "isMultiHop": False,
            "source": "l0_rule",
            "confidence": 1.0,
            "latencyMs": 0.0,
        }

    rule_kind = detect(q)
    rule_multi = is_multi_hop(q, matched_product_count=matched_product_count)
    has_neg = any(w in q for w in _OPS_NEGATION_WORDS)

    # 极简明确寒暄/自我介绍/纯顾客拒接 → L0 直接毫秒拦截
    if rule_kind in ("about", "unsupported") and not has_neg:
        return {
            "intent": rule_kind,
            "isMultiHop": False,
            "source": "l0_rule",
            "confidence": 1.0,
            "latencyMs": 0.0,
        }

    # 明确显式多跳（含两个及以上关键词/多商品/顺便）且无否定词 → L0 直接升级 ReAct
    if rule_multi and not has_neg:
        return {
            "intent": "multi_hop",
            "isMultiHop": True,
            "source": "l0_rule",
            "confidence": 0.98,
            "latencyMs": 0.0,
        }

    # 其余（单品模糊、隐式无关键词、否定转折、隐式多跳、多轮短追问）交给 L1 INT8 ONNX
    try:
        from app.config import settings
        from app.services import onnx_router

        thr = float(confidence_threshold if confidence_threshold is not None else getattr(settings, "INTENT_ROUTER_CONFIDENCE_THRESHOLD", 0.72))
        pred = onnx_router.predict_ops(q, prev_context=prev_context)
    except Exception:  # noqa: BLE001
        pred = None
        thr = 0.72

    if not pred:
        return {
            "intent": rule_kind,
            "isMultiHop": rule_multi,
            "source": "rule_fallback",
            "confidence": 0.5,
            "latencyMs": 0.0,
        }

    lb = str(pred.get("label") or rule_kind)
    conf = float(pred.get("confidence") or 0.0)
    lat = float(pred.get("latency_ms") or 0.0)
    if conf < thr:
        return {
            "intent": rule_kind,
            "isMultiHop": rule_multi,
            "source": "l2_low_conf_rule",
            "confidence": conf,
            "latencyMs": lat,
            "top2": pred.get("top2", []),
        }

    if lb == "guard_reject":
        mapped = "unsupported" if any(w in q for w in ("退", "改", "快递", "发什么", "便宜", "买", "补发", "坏了")) else "about"
        return {
            "intent": mapped,
            "isMultiHop": False,
            "source": "l1_onnx",
            "confidence": conf,
            "latencyMs": lat,
            "modelFile": pred.get("model_file", ""),
            "top2": pred.get("top2", []),
        }

    if lb == "multi_hop":
        return {
            "intent": "multi_hop",
            "isMultiHop": True,
            "source": "l1_onnx",
            "confidence": conf,
            "latencyMs": lat,
            "modelFile": pred.get("model_file", ""),
            "top2": pred.get("top2", []),
        }

    return {
        "intent": lb,
        "isMultiHop": False,
        "source": "l1_onnx",
        "confidence": conf,
        "latencyMs": lat,
        "modelFile": pred.get("model_file", ""),
        "top2": pred.get("top2", []),
    }
