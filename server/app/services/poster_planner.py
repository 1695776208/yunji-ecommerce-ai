"""免费海报策划 & 分镜镜头智能派发器。

核心链路：
1. 若商品有实拍图且视觉通道可用（智谱免费 glm-4.6v-flash），先提取商品外观锚点
   （品类、材质、主色、结构特征），保证 5 张免费海报的商品外观风格高度一致；
2. 策划 5 张差异化商业电商海报 Prompt（支持基于商品自动策划 5 幕海报，也支持直接按当前分镜表
   逐镜定制海报），全程强制「纯净商业摄影、无文字/价格牌/水印」，既能直接当海报看，
   又不会在后续喂给免费 CogVideoX 图生视频或压字幕时产生乱码文字；
3. 按镜头运镜、场景语义与顺序权重，将海报智能派发到分镜的各个镜头（shot.image + shot.params）。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.services import llm, render, vision

logger = logging.getLogger(__name__)

# 标准 5 幕电商短视频/种草海报模板（对应黄金 5 镜节奏）
DEFAULT_POSTER_SLOTS: list[dict[str, str]] = [
    {
        "role": "首图钩子",
        "camera": "全景",
        "title": "场景引入与氛围首图",
        "scene_hint": "充满代入感的真实生活/户外环境全景构图，温暖自然光线，第一眼吸睛的种草主视觉",
    },
    {
        "role": "主体高光",
        "camera": "中景",
        "title": "商品正面高光主图",
        "scene_hint": "高级商业棚拍中景正面构图，干净柔和背景与轮廓高光，完整凸显商品精致造型",
    },
    {
        "role": "细节特写",
        "camera": "特写",
        "title": "材质与工艺微距特写",
        "scene_hint": "近距离微距特写镜头，浅景深背景虚化，清晰呈现材质纹理、接口工艺与精致细节",
    },
    {
        "role": "使用场景",
        "camera": "中景",
        "title": "真实体验与使用瞬间",
        "scene_hint": "真实自然的使用状态中景实拍，柔和日光与生活感桌面/户外陈设，传递舒适好用的体验",
    },
    {
        "role": "氛围收尾",
        "camera": "俯拍",
        "title": "精致陈列氛围收尾图",
        "scene_hint": "高颜值俯拍美学陈列构图，搭配克制和谐的配饰道具与高级光影层次，适合作为转化收尾画面",
    },
    {
        "role": "多角度补充",
        "camera": "中景",
        "title": "侧面轮廓与收纳展示",
        "scene_hint": "侧45度商业摄影构图，展现轻巧便携与整体比例美感，柔和自然阴影",
    },
]

NO_TEXT_SUFFIX = (
    "商业广告级实拍摄影质感，构图饱满高级，光影自然柔和，色彩统一协调。"
    "画面绝对纯净：禁止出现任何汉字、英文字母、数字、促销标签、价格牌、logo、水印、边框或拼图分割线。"
)

CAMERA_STYLE_HINT: dict[str, str] = {
    "特写": "微距特写镜头，极浅景深虚化背景，聚焦材质与细节工艺",
    "中景": "商业棚拍/实景中景构图，主体居中偏下留出呼吸感，轮廓光突出立体感",
    "全景": "开阔电影感全景环境构图，主体与场景和谐融合，营造强代入氛围",
    "俯拍": "高角度俯拍（flat-lay）桌面美学陈列构图，层次清晰高级",
}


def _clean_text(text: str, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


async def extract_visual_anchor(
    product_title: str,
    product_description: str = "",
    product_image: str = "",
    facts: list[Any] | None = None,
) -> dict[str, Any]:
    """结合免费视觉模型（glm-4.6v-flash）与商品事实，产出跨海报的外观一致性锚点。"""
    anchor_parts: list[str] = []
    if product_title:
        anchor_parts.append(f"商品：{product_title.strip()}")

    vision_detail: dict[str, Any] | None = None
    img_path = render.resolve_image(product_image) if product_image else None
    if img_path and vision.is_configured():
        raw, mime = render.load_image_bytes(img_path)
        if raw:
            try:
                vision_detail = await vision.describe(raw, mime)
                parts = []
                if vision_detail.get("category"):
                    parts.append(f"品类为{vision_detail['category']}")
                if vision_detail.get("colors"):
                    parts.append("配色以" + "、".join(vision_detail["colors"][:3]) + "为主")
                if vision_detail.get("material"):
                    parts.append("材质可见" + "、".join(vision_detail["material"][:3]))
                if vision_detail.get("structure"):
                    parts.append("结构特征：" + "、".join(vision_detail["structure"][:3]))
                if parts:
                    anchor_parts.append("；".join(parts))
            except Exception as exc:  # noqa: BLE001  视觉失败不阻塞生图主流程
                logger.warning("poster visual anchor vision fallback: %s", exc)

    if product_description:
        anchor_parts.append(f"简介：{_clean_text(product_description, 100)}")

    fact_texts = []
    for f in facts or []:
        t = str(f.get("text") if isinstance(f, dict) else f).strip()
        if t and not re.search(r"库存|售价|平台|元", t):
            fact_texts.append(t)
    if fact_texts:
        anchor_parts.append("核心卖点：" + "；".join(fact_texts[:3]))

    return {
        "anchorText": "。".join(anchor_parts) or (product_title or "电商商品"),
        "usedVision": bool(vision_detail),
        "visionDetail": vision_detail or {},
    }


def _fallback_poster_specs(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None,
    count: int,
    style: str = "",
) -> list[dict[str, Any]]:
    """无 LLM 或 LLM 波动时的确定性海报策划兜底，保证 100% 可出图。"""
    specs: list[dict[str, Any]] = []
    style_clause = f"整体视觉风格：{style.strip()}。" if style.strip() else ""

    if shots:
        chosen_shots = shots[:count]
        for idx in range(count):
            if idx < len(chosen_shots):
                s = chosen_shots[idx]
                cam = render._normalize_camera(str(s.get("camera") or "中景"))
                visual = _clean_text(str(s.get("visual") or ""), 120)
                caption = _clean_text(str(s.get("caption") or s.get("narration") or ""), 30)
                role = f"镜{s.get('seq', idx + 1)}配图"
                title = caption or f"第 {idx + 1} 镜·{cam}海报"
                cam_hint = CAMERA_STYLE_HINT.get(cam, CAMERA_STYLE_HINT["中景"])
                prompt = (
                    f"高端电商海报实拍画面。{visual_anchor}。"
                    f"镜头场景：{visual or title}。{cam_hint}。{style_clause}{NO_TEXT_SUFFIX}"
                )
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": role,
                        "camera": cam,
                        "title": title[:40],
                        "prompt": prompt[:820],
                        "targetShotId": str(s.get("id") or ""),
                    }
                )
            else:
                slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
                prompt = (
                    f"高端电商海报实拍画面。{visual_anchor}。"
                    f"{slot['scene_hint']}。{style_clause}{NO_TEXT_SUFFIX}"
                )
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": slot["role"],
                        "camera": slot["camera"],
                        "title": slot["title"],
                        "prompt": prompt[:820],
                        "targetShotId": "",
                    }
                )
        return specs

    for idx in range(count):
        slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
        prompt = (
            f"高端电商种草海报摄影，主体为「{product_title}」。{visual_anchor}。"
            f"{slot['scene_hint']}。{style_clause}{NO_TEXT_SUFFIX}"
        )
        specs.append(
            {
                "seq": idx + 1,
                "role": slot["role"],
                "camera": slot["camera"],
                "title": slot["title"],
                "prompt": prompt[:820],
                "targetShotId": "",
            }
        )
    return specs


async def plan_posters(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None = None,
    count: int = 5,
    ratio: str = "9:16",
    style: str = "",
) -> list[dict[str, Any]]:
    """用大模型为商品/分镜策划 N 张风格统一、构图互补的无文字商业海报 Prompt。"""
    count = max(1, min(int(count or 5), 8))
    fallback = _fallback_poster_specs(product_title, visual_anchor, shots, count, style)
    if not llm.is_configured():
        return fallback

    shot_summary = []
    if shots:
        for s in shots[:count]:
            shot_summary.append(
                {
                    "seq": s.get("seq"),
                    "camera": render._normalize_camera(str(s.get("camera") or "中景")),
                    "visual": _clean_text(str(s.get("visual") or ""), 80),
                    "narration": _clean_text(str(s.get("narration") or ""), 40),
                }
            )

    sys_prompt = (
        "你是资深商业摄影与电商短视频美术指导。请为同一款商品策划一组视觉风格统一、景别错落的海报摄影 Prompt，"
        "这些图片既用作商品种草海报，也将作为分镜视频的首帧底图供 AI 图生视频使用。\n"
        "硬性要求：\n"
        "1) 所有海报必须严格保持同一商品的外观、配色、材质一致，不得跨图换外形；\n"
        "2) 每张图只描绘一个完整、连贯的摄影画面，不要拼图、不要九宫格、不要画中画；\n"
        "3) 画面必须绝对干净无文字：严禁在提示词里要求画文字、标题、价格、logo、标签、水印；\n"
        "4) camera 只能从「全景」「中景」「特写」「俯拍」中选，且相邻两张尽量错开景别；\n"
        "5) 每条 prompt 80–160 字中文，具体描述主体摆放、光线质感、背景氛围与景深；\n"
        "6) 只输出 JSON，不要任何解释。"
    )

    if shot_summary:
        task_desc = (
            f"当前已有分镜脚本，请严格对齐以下 {len(shot_summary)} 个镜头（共输出 {count} 张海报）：\n"
            f"{json.dumps(shot_summary, ensure_ascii=False)}"
        )
    else:
        slots_hint = [
            {"seq": i + 1, "role": DEFAULT_POSTER_SLOTS[i % len(DEFAULT_POSTER_SLOTS)]["role"],
             "camera": DEFAULT_POSTER_SLOTS[i % len(DEFAULT_POSTER_SLOTS)]["camera"]}
            for i in range(count)
        ]
        task_desc = (
            f"请按电商 5 幕种草节奏输出 {count} 张差异化海报，参考槽位：\n"
            f"{json.dumps(slots_hint, ensure_ascii=False)}"
        )

    user_prompt = (
        f"【商品外观锚点】{visual_anchor}\n"
        f"【画面比例】{ratio}\n"
        f"{('【期望视觉风格】' + style.strip() + chr(10)) if style.strip() else ''}"
        f"{task_desc}\n\n"
        '输出 JSON：{"posters":[{"seq":1,"role":"首图钩子","camera":"全景","title":"简短中文标题（≤16字）","prompt":"详细摄影画面描述"}]}'
    )

    try:
        data = await llm.chat_json(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.6,
            max_tokens=2048,
        )
        raw_list = data.get("posters") if isinstance(data.get("posters"), list) else []
    except Exception as exc:  # noqa: BLE001
        logger.warning("poster planner LLM failed, using deterministic fallback: %s", exc)
        return fallback

    if not raw_list:
        return fallback

    result: list[dict[str, Any]] = []
    for idx in range(count):
        base = fallback[idx]
        item = raw_list[idx] if idx < len(raw_list) and isinstance(raw_list[idx], dict) else {}
        cam = render._normalize_camera(str(item.get("camera") or base["camera"]))
        role = _clean_text(str(item.get("role") or base["role"]), 24) or base["role"]
        title = _clean_text(str(item.get("title") or base["title"]), 36) or base["title"]
        prompt_body = _clean_text(str(item.get("prompt") or ""), 650)
        if not prompt_body:
            full_prompt = base["prompt"]
        else:
            # 强制追加无文字硬约束，避免生图出乱码汉字
            full_prompt = f"{prompt_body}。{NO_TEXT_SUFFIX}"
        result.append(
            {
                "seq": idx + 1,
                "role": role,
                "camera": cam,
                "title": title,
                "prompt": full_prompt[:860],
                "targetShotId": base.get("targetShotId", ""),
            }
        )
    return result


def _keywords(text: str) -> set[str]:
    """提取中文 2-gram 与英文词用于轻量语义匹配（零外部依赖）。"""
    clean = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]+", " ", (text or "").lower()).strip()
    tokens: set[str] = set()
    for part in clean.split():
        if re.fullmatch(r"[a-z0-9]+", part):
            if len(part) >= 2:
                tokens.add(part)
        else:
            if len(part) <= 2:
                tokens.add(part)
            else:
                for i in range(len(part) - 1):
                    tokens.add(part[i : i + 2])
    return tokens


def match_posters_to_shots(
    shots: list[dict[str, Any]],
    posters: list[dict[str, Any]],
    storyboard_id: str = "",
    manual_mapping: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """将海报列表智能派发到各个分镜镜头。

    返回列表：[{"shotId", "seq", "poster", "reason"}]。
    规则优先级：
    1. 若传入 manual_mapping（{shotId: posterId}），严格按指定映射；
    2. 若海报就是为当前分镜逐镜生成的且数量覆盖全部镜头，按序号 1 对 1 精准派发；
    3. 否则按「运镜一致 + 首尾位置角色匹配 + 画面关键词重合 + 尽量不重复」综合评分派发。
    """
    if not shots or not posters:
        return []

    by_id = {str(p["id"]): p for p in posters}
    ordered_shots = sorted(shots, key=lambda s: int(s.get("seq") or 0))
    ordered_posters = sorted(posters, key=lambda p: int(p.get("seq") or 0))

    # 1) 手动显式映射
    if manual_mapping:
        out: list[dict[str, Any]] = []
        for s in ordered_shots:
            sid = str(s.get("id") or "")
            pid = manual_mapping.get(sid)
            if pid and pid in by_id:
                out.append(
                    {
                        "shotId": sid,
                        "seq": s.get("seq"),
                        "poster": by_id[pid],
                        "reason": "手动指定",
                    }
                )
        return out

    # 2) 为本分镜定制的同批海报 → 按 seq 一一对应
    same_board = [
        p for p in ordered_posters if storyboard_id and str(p.get("storyboardId") or "") == storyboard_id
    ]
    if len(same_board) >= len(ordered_shots):
        return [
            {
                "shotId": str(s.get("id") or ""),
                "seq": s.get("seq"),
                "poster": same_board[i],
                "reason": "本分镜逐镜定制对应",
            }
            for i, s in enumerate(ordered_shots)
        ]

    # 3) 跨商品/通用海报库 → 语义 + 运镜 + 首尾位智能匹配（优先不重复）
    pool = list(ordered_posters)
    used_ids: set[str] = set()
    assignments: list[dict[str, Any]] = []
    n_shots = len(ordered_shots)

    for idx, s in enumerate(ordered_shots):
        shot_cam = render._normalize_camera(str(s.get("camera") or "中景"))
        shot_kw = _keywords(f"{s.get('visual', '')} {s.get('caption', '')} {s.get('narration', '')}")

        best_poster: dict[str, Any] | None = None
        best_score = -10**9
        best_reason = "按顺序轮巡匹配"

        candidates = [p for p in pool if str(p["id"]) not in used_ids] or pool
        for p_idx, p in enumerate(candidates):
            score = 0.0
            reasons: list[str] = []
            p_cam = render._normalize_camera(str(p.get("camera") or "中景"))
            p_role = str(p.get("role") or "")
            p_kw = _keywords(f"{p_role} {p.get('title', '')} {p.get('prompt', '')}")

            if p_cam == shot_cam:
                score += 6.0
                reasons.append(f"运镜匹配({shot_cam})")

            if idx == 0 and any(k in p_role for k in ("钩子", "首图", "场景", "镜1")):
                score += 5.0
                reasons.append("首镜钩子位")
            elif idx == n_shots - 1 and any(k in p_role for k in ("收尾", "氛围", "转化", f"镜{n_shots}")):
                score += 5.0
                reasons.append("收尾转化位")
            elif idx == 1 and any(k in p_role for k in ("主体", "高光", "镜2")):
                score += 3.0
                reasons.append("主体展示位")

            overlap = len(shot_kw & p_kw)
            if overlap:
                score += min(overlap * 1.2, 6.0)
                reasons.append(f"语义命中{overlap}词")

            # 轻微序号亲和，打破同分并列
            p_seq = int(p.get("seq") or (p_idx + 1))
            score -= abs((idx + 1) - p_seq) * 0.25

            if score > best_score:
                best_score = score
                best_poster = p
                best_reason = " · ".join(reasons) if reasons else "按分镜节奏分配"

        assert best_poster is not None
        used_ids.add(str(best_poster["id"]))
        assignments.append(
            {
                "shotId": str(s.get("id") or ""),
                "seq": s.get("seq"),
                "poster": best_poster,
                "reason": best_reason,
            }
        )

    return assignments
