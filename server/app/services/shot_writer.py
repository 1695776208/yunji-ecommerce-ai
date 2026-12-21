"""分镜 AI 生成：商品事实 + 爆款结构参考 → LLM → 可出片的分镜表。

职责边界：
- 本模块只负责「生成 + 结构归一化」，不做合规改写；
  合规判定统一交给 validator（门禁必须先看见问题，不能被静默修补掩盖）。
- 未配 Key 时抛 LLMNotConfigured，由 API 层转成明确错误，绝不返回假分镜。
"""
from __future__ import annotations

import json
import logging

from app.services import llm, rag

logger = logging.getLogger(__name__)

MIN_SHOTS = 3
MAX_SHOTS = 8
MIN_DURATION = 1.5        # 单镜下限：低于 1.5s 观众读不完字幕
MAX_DURATION = 7.0        # 单镜上限：超过 7s 完播率显著下滑
DEFAULT_DURATION = 3.0
CHARS_PER_SEC = 4.5       # 中文 TTS 实测约 4.5 字/秒；按此校准估时，避免出片后时长暴涨 40%
TARGET_SECONDS = 24       # 建议总时长，仅作提示，超了由门禁报
MAX_NARRATION = 26        # 口播上限（26/4.5 ≈ 5.8s，配合 5–6 镜守住 28s 总长）
MAX_CAPTION = 18

CAMERAS = ("全景", "中景", "近景", "特写", "俯拍", "推镜", "拉镜")
TRANSITIONS = ("硬切", "淡入淡出", "叠化", "划像", "黑场")
SHOT_TYPES = ("image", "video")

SYSTEM_PROMPT = (
    "你是电商短视频分镜编剧，输出可直接进入渲染管线的分镜表。硬约束：\n"
    "1) 只使用给定商品事实与参考结构，禁止编造参数、价格、销量、资质、认证；\n"
    "2) 禁用广告法极限词：最、第一、顶级、国家级、唯一、全网最好、史上最低、永久；\n"
    "3) 价格只能等于给定事实中的价格，不得出现第二个价格；\n"
    "4) 事实未写明活动，禁止承诺「限时、秒杀、立减、前 N 名、买一送一」；\n"
    "5) 口播每镜 ≤ 22 字、字幕 ≤ 16 字，口语化、可直接朗读，不要书面语；\n"
    "6) 镜头 5–6 个，单镜 3–6 秒，总时长控制在 20–28 秒（超 30 秒完播率明显下滑）；\n"
    "7) 第 1 镜必须是 3 秒内的钩子（痛点/反差/场景），最后一镜给行动指引；\n"
    "8) duration 必须按「口播字数 ÷ 4.5」估算（例如 20 字 ≈ 4.4 秒），不要猜 3 秒；\n"
    "8) 只输出 JSON，不要解释。"
)


def _facts_text(facts: list) -> str:
    """facts 可能是 [{id,text}] 或纯字符串，统一成可读行。"""
    lines: list[str] = []
    for f in facts or []:
        if isinstance(f, dict):
            t = str(f.get("text") or f.get("value") or "").strip()
        else:
            t = str(f).strip()
        if t:
            lines.append(f"- {t}")
    return "\n".join(lines) or "（无）"


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _normalize(raw_shots: list) -> list[dict]:
    """按 seq 递增、start 累加、时长夹紧，产出结构自洽的分镜表。"""
    shots: list[dict] = []
    cursor = 0.0
    for i, s in enumerate(raw_shots[:MAX_SHOTS], 1):
        if not isinstance(s, dict):
            continue
        try:
            dur = float(s.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        # 口播字数决定真实配音长度；模型给的 duration 常偏短，取两者较大值
        narration = _clip(str(s.get("narration") or ""), MAX_NARRATION)
        speech_sec = len(narration) / CHARS_PER_SEC if narration else DEFAULT_DURATION
        dur = round(max(MIN_DURATION, min(MAX_DURATION, max(dur, speech_sec))), 2)
        camera = str(s.get("camera") or "中景").strip()
        transition = str(s.get("transition") or "硬切").strip()
        shot_type = str(s.get("type") or "image").strip()
        shots.append(
            {
                "seq": i,
                "start": round(cursor, 2),
                "duration": dur,
                "visual": _clip(str(s.get("visual") or ""), 60),
                "image": "",
                "narration": narration,
                "caption": _clip(str(s.get("caption") or s.get("narration") or ""), MAX_CAPTION),
                "camera": camera if camera in CAMERAS else "中景",
                "transition": transition if transition in TRANSITIONS else "硬切",
                "type": shot_type if shot_type in SHOT_TYPES else "image",
                "params": {},
            }
        )
        cursor += dur
    return shots


async def write_shots(
    product_title: str,
    facts: list,
    hits: list[dict],
    ratio: str = "9:16",
    extra: str = "",
) -> dict:
    """生成分镜。返回 {shots, rationale, seconds}；失败抛 LLM 异常。"""
    context = rag.build_context(hits, limit=4)
    user_prompt = (
        f"【商品】{product_title}\n"
        f"【画面比例】{ratio}\n"
        f"【可用事实】\n{_facts_text(facts)}\n\n"
        f"【爆款结构参考】\n{context or '（无）'}\n"
        f"{('【补充要求】' + extra) if extra else ''}\n"
        '输出 JSON：{"shots":[{"duration":3.0,"visual":"画面构图描述",'
        '"narration":"口播原文","caption":"字幕","camera":"特写",'
        '"transition":"硬切","type":"image"}],"rationale":"结构与节奏说明"}'
    )
    data = await llm.chat_json(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.65,
    )
    raw = data.get("shots") if isinstance(data.get("shots"), list) else []
    shots = _normalize(raw)
    if len(shots) < MIN_SHOTS:
        raise llm.LLMError(
            f"模型只返回 {len(shots)} 个可用镜头（需 ≥{MIN_SHOTS}），请重试或检查事实与素材"
        )
    return {
        "shots": shots,
        "rationale": _clip(str(data.get("rationale") or ""), 200),
        "seconds": round(sum(s["duration"] for s in shots), 2),
    }


# ---------- 只补空字段，不动用户已排好的结构 ----------
FILL_SYSTEM_PROMPT = (
    "你是电商短视频分镜编剧。用户已经排好镜头结构，你只负责补全缺失的文案。硬约束：\n"
    "1) 只输出被要求补全的镜头，不要新增、删除、重排镜头；\n"
    "2) 镜头时长、运镜、转场由用户决定，你不得修改，也不得建议修改；\n"
    "3) 口播字数必须落在该镜时长允许的范围内（每镜上限 = 时长 × 4.5 字），宁可少写也不要超；\n"
    "4) 只使用给定商品事实与参考结构，禁止编造参数、价格、销量、资质、认证；\n"
    "5) 禁用广告法极限词：最、第一、顶级、国家级、唯一、全网最好、史上最低、永久；\n"
    "6) 价格只能等于给定事实中的价格，不得出现第二个价格；\n"
    "7) 事实未写明活动，禁止承诺「限时、秒杀、立减、前 N 名、买一送一」；\n"
    "8) 口播口语化、可直接朗读；字幕是口播的精简版，不要书面语；\n"
    "9) 只输出 JSON，不要解释。"
)


def _fill_limit(duration: float) -> int:
    """该镜时长能容纳的口播字数上限（中文 TTS 约 4.5 字/秒）。"""
    return max(6, min(MAX_NARRATION, int(float(duration or DEFAULT_DURATION) * CHARS_PER_SEC)))


async def fill_missing(
    shots: list[dict],
    product_title: str,
    facts: list,
    hits: list[dict],
    ratio: str = "9:16",
) -> dict:
    """为缺文案的镜头补 visual / narration / caption。

    **只写空字段**：用户已填的内容一律保留，镜头数量、顺序、时长、运镜、转场全部不动。
    返回 {updates: {seq: {visual,narration,caption}}, rationale, filled}。
    """
    todo = []
    for s in shots:
        raw_seq = s.get("seq")
        if raw_seq is None:
            continue
        try:
            seq = int(raw_seq)
        except (TypeError, ValueError):
            continue
        # 注意：seq 从 0 开始（前端按数组下标提交），不能用 `if not seq` 判断，
        # 否则第 1 个镜头永远被漏掉——曾因此只补全了 5 镜里的 4 镜。
        need = {
            "visual": not str(s.get("visual") or "").strip(),
            "narration": not str(s.get("narration") or "").strip(),
            "caption": not str(s.get("caption") or "").strip(),
        }
        if any(need.values()):
            todo.append((seq, s, need))

    if not todo:
        return {"updates": {}, "rationale": "", "filled": 0}

    skeleton = []
    for seq, s, need in todo:
        duration = float(s.get("duration") or DEFAULT_DURATION)
        skeleton.append(
            {
                "seq": seq,
                "duration": duration,
                "camera": s.get("camera") or "中景",
                "transition": s.get("transition") or "硬切",
                "narrationMaxChars": _fill_limit(duration),
                "已有画面描述": str(s.get("visual") or "").strip() or "（无，需要你写）",
                "已有口播": str(s.get("narration") or "").strip() or "（无，需要你写）",
                "需要补": [k for k, v in need.items() if v],
            }
        )

    context = rag.build_context(hits, limit=4)
    user_prompt = (
        f"【商品】{product_title}\n"
        f"【画面比例】{ratio}\n"
        f"【可用事实】\n{_facts_text(facts)}\n\n"
        f"【爆款结构参考】\n{context or '（无）'}\n\n"
        f"【待补全的镜头】（seq 必须原样返回，只补「需要补」里列出的字段）\n"
        f"{json.dumps(skeleton, ensure_ascii=False, indent=1)}\n\n"
        '输出 JSON：{"shots":[{"seq":1,"visual":"画面构图描述","narration":"口播原文",'
        '"caption":"字幕"}],"rationale":"补全思路"}'
    )
    data = await llm.chat_json(
        [
            {"role": "system", "content": FILL_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.5,
    )

    raw = data.get("shots") if isinstance(data.get("shots"), list) else []
    want = {seq: (s, need) for seq, s, need in todo}
    updates: dict[int, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            seq = int(item.get("seq") or 0)
        except (TypeError, ValueError):
            continue
        if seq not in want or seq in updates:
            continue  # 模型越界返回的镜头一律丢弃，绝不改动用户结构
        shot, need = want[seq]
        patch: dict[str, str] = {}
        if need["narration"]:
            patch["narration"] = _clip(str(item.get("narration") or ""), _fill_limit(shot.get("duration")))
        if need["visual"]:
            patch["visual"] = _clip(str(item.get("visual") or ""), 60)
        if need["caption"]:
            caption = str(item.get("caption") or "").strip()
            if not caption:
                caption = patch.get("narration") or str(shot.get("narration") or "")
            patch["caption"] = _clip(caption, MAX_CAPTION)
        if patch:
            updates[seq] = patch

    return {
        "updates": updates,
        "rationale": _clip(str(data.get("rationale") or ""), 200),
        "filled": len(updates),
    }
