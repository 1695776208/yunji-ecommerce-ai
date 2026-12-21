"""多模态图片理解：把商品图交给视觉模型，拿回品类/材质/结构等语义标签。

设计原则：
- 只在显式配置 `LLM_VISION_MODEL` 时才调用。不拿纯文本模型硬试，
  避免每次上传都打一次必然失败的请求（慢且无意义）。
- 未配置时返回 `None` 与明确原因，由调用方如实告知用户，绝不编造标签。
"""
from __future__ import annotations

import base64
import logging

from app.config import settings
from app.services import llm

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是电商商品图分析员。只描述图片里真实可见的内容，看不清就写「不确定」。"
    "禁止推测品牌、认证、材质等级、产地等不可见信息。只输出 JSON。"
)

USER_PROMPT = (
    "分析这张商品图，输出 JSON："
    '{"category":"品类（如 折叠椅 / 保温杯）",'
    '"material":["可见材质"],"structure":["可见结构特征"],'
    '"colors":["主要颜色"],"scene":"场景（白底棚拍 / 居家实景 / 户外实景 / 不确定）",'
    '"sellingPoints":["可作为卖点的可见特征，最多3条"],'
    '"confidence":0.0-1.0}'
)


def is_configured() -> bool:
    return settings.vision_configured


def reason_unavailable() -> str:
    if not settings.vision_api_key:
        return (
            "语义标签（品类、材质、卖点）需多模态模型；当前无可用密钥，"
            "故不输出任何推断性标签，只给可验证的客观特征"
        )
    if not settings.LLM_VISION_MODEL:
        return (
            f"语义标签需多模态模型；当前 LLM_MODEL={settings.LLM_MODEL} 为纯文本模型，"
            "不支持图片输入。在 server/.env 配置 LLM_VISION_MODEL 后自动生效"
            "（智谱免费可用 glm-4.6v-flash，需同时填 VISION_BASE_URL 与 VISION_API_KEY，"
            "因为文本供应商 DeepSeek 没有视觉模型）"
        )
    return "多模态模型不可用"


async def describe(image_bytes: bytes, mime: str) -> dict:
    """返回 {tags, category, material, structure, scene, sellingPoints, confidence}。

    上游失败抛出 llm.LLMError，由调用方决定是降级还是报错。
    """
    b64 = base64.b64encode(image_bytes).decode()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": USER_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        },
    ]
    data = await llm.chat_json(
        messages,
        model=settings.LLM_VISION_MODEL,
        base_url=settings.vision_base_url,
        api_key=settings.vision_api_key,
        temperature=0.2,
        # 部分多模态模型不接受 response_format=json_object，靠提示词约束即可
        json_mode=False,
    )

    def _list(key: str, limit: int = 6) -> list[str]:
        v = data.get(key)
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list):
            return []
        return [str(x).strip()[:24] for x in v if str(x).strip()][:limit]

    category = str(data.get("category") or "").strip()[:24]
    material = _list("material")
    structure = _list("structure")
    colors = _list("colors", 4)
    selling = _list("sellingPoints", 3)
    tags = [t for t in [category, *material, *structure, *colors] if t]

    try:
        confidence = round(float(data.get("confidence") or 0), 2)
    except (TypeError, ValueError):
        confidence = 0.0

    return {
        "tags": tags[:8],
        "category": category,
        "material": material,
        "structure": structure,
        "colors": colors,
        "scene": str(data.get("scene") or "").strip()[:24],
        "sellingPoints": selling,
        "confidence": max(0.0, min(1.0, confidence)),
    }
