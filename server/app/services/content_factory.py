"""AI 内容工厂：商品 → RAG 召回爆款片段 → 平台化 Prompt → LLM 生成。

平台模板独立存放（Prompt 不写死在调用处），便于版本化与迭代。
"""
from __future__ import annotations

import json
import logging

from app.services import llm, rag

logger = logging.getLogger(__name__)

PLATFORM_TEMPLATES: dict[str, dict] = {
    "小红书": {
        "style": "种草笔记，第一人称，口语化，emoji 适度，先痛点后卖点，结尾引导互动",
        "format": "标题（20字内，带情绪钩子）+ 正文（300-500字，分3-4段）+ 5个话题标签",
    },
    "抖音": {
        "style": "口播短视频文案，前3秒强钩子，短句，节奏快，每句≤15字",
        "format": "黄金3秒钩子 + 3-5个卖点短句 + 行动号召；口语化、可直接朗读",
    },
    "微信公众号": {
        "style": "长图文，专业但不生硬，有小标题，逻辑递进",
        "format": "标题 + 导语 + 3个小标题段落 + 结尾总结与购买引导",
    },
    "今日头条": {
        "style": "资讯化表达，观点先行，事实支撑",
        "format": "标题（含信息点）+ 导语 + 3段论述 + 结尾观点",
    },
    "知乎": {
        "style": "问答体，理性分析，有对比与取舍",
        "format": "标题设为问题 + 直接回答 + 3点论据 + 总结建议",
    },
    "拼多多": {
        "style": "促销导购，突出价格优势与实惠，短平快",
        "format": "商品标题（含卖点词）+ 3条核心卖点 + 价格/优惠说明",
    },
    "1688": {
        "style": "批发供货，突出起订量、价格阶梯、供货能力",
        "format": "商品标题 + 规格参数 + 供货/起订说明 + 卖点",
    },
}

SYSTEM_PROMPT = (
    "你是资深电商内容策划。严格遵守：\n"
    "1) 只使用给定商品事实与知识库片段，不编造参数、价格、销量、资质；\n"
    "2) 不使用广告法极限词（最/第一/顶级/国家级/唯一等）；\n"
    "3) 价格必须与给定事实一致，促销必须写明条件；\n"
    "4) 输出严格 JSON，不要多余解释。"
)


async def generate_one(
    product: dict, platform: str, hits: list[dict], tone: str
) -> dict:
    tpl = PLATFORM_TEMPLATES.get(platform, PLATFORM_TEMPLATES["小红书"])
    context = rag.build_context(hits)
    fact_block = (
        f"商品：{product.get('title')}\n"
        f"价格：{product.get('price')} 元（成本 {product.get('cost')} 元）\n"
        f"库存：{product.get('stock')}\n"
        f"平台：{product.get('platform')}\n"
        f"来源：{product.get('source')}"
    )
    user_prompt = (
        f"【商品事实】\n{fact_block}\n\n"
        f"【可参考的爆款片段】\n{context or '（无）'}\n\n"
        f"【平台要求】{platform}｜风格：{tpl['style']}｜结构：{tpl['format']}｜语气：{tone}\n\n"
        '输出 JSON：{"title": "...", "body": "...", "tags": ["..."], "quality": 0-100 的自评分数}'
    )
    data = await llm.chat_json(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.7,
    )
    return {
        "platform": platform,
        "title": str(data.get("title", ""))[:120],
        "body": str(data.get("body", "")),
        "tags": data.get("tags", []) if isinstance(data.get("tags"), list) else [],
        "quality": int(data.get("quality", 0) or 0),
        "citations": [{"title": h["title"], "score": h["score"]} for h in hits[:3]],
    }


async def generate_all(
    product: dict, platforms: list[str], tone: str, search_fn
) -> list[dict]:
    """逐平台生成；RAG 召回一次复用。单平台失败不影响其它平台。"""
    query = f"{product.get('title', '')} 卖点 种草"
    hits = search_fn(query) if search_fn else []
    results: list[dict] = []
    for platform in platforms:
        try:
            results.append(await generate_one(product, platform, hits, tone))
        except Exception as exc:
            logger.warning("generate failed platform=%s: %s", platform, exc)
            results.append(
                {"platform": platform, "error": str(exc)[:200], "title": "", "body": ""}
            )
    return results
