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

# 标准 5 幕连贯故事弧（起→承→转→合→尾），强调同一时空、同一色调、同一件商品
DEFAULT_POSTER_SLOTS: list[dict[str, str]] = [
    {
        "role": "首图钩子",
        "camera": "全景",
        "title": "故事开篇 · 场景引入",
        "scene_hint": "同一生活空间全景开篇，柔和自然光斜照，主体完整亮相并留出呼吸感，第一眼建立统一色调与故事氛围",
    },
    {
        "role": "主体高光",
        "camera": "中景",
        "title": "承接展示 · 核心造型",
        "scene_hint": "保持与首图相同的场景光线与背景色调，镜头拉近至中景 45° 展现同一件商品的完整轮廓、配色与核心比例",
    },
    {
        "role": "细节特写",
        "camera": "特写",
        "title": "转折证明 · 材质工艺",
        "scene_hint": "近景特写同一件商品，镜头靠近但仍保留约三分之二的整体轮廓与最具辨识度的部件，展示同色材质纹理与车线做工，同侧柔和窗光，背景同色系柔焦",
    },
    {
        "role": "使用场景",
        "camera": "中景",
        "title": "体验融合 · 真实瞬间",
        "scene_hint": "在同色系、同光线氛围的连续空间里，呈现自然真实的日常使用/上身/手持瞬间，呼应前文卖点",
    },
    {
        "role": "氛围收尾",
        "camera": "俯拍",
        "title": "温暖收尾 · 呼应首图",
        "scene_hint": "与首图同空间同道具同光影的俯拍美学定格，画面克制高级、情绪圆满收束，适合转化收尾",
    },
    {
        "role": "多角度补充",
        "camera": "中景",
        "title": "侧面轮廓与收纳展示",
        "scene_hint": "保持相同场景光线与配色，侧 45 度展示同一件商品的便携收纳与整体比例美感",
    },
]

NO_TEXT_SUFFIX = (
    "商业广告级实拍摄影质感，构图高级，自然光影。"
    "禁止出现任何汉字、英文字母、数字、价格牌、logo、水印、边框或拼图分割线。"
)

CAMERA_STYLE_HINT: dict[str, str] = {
    "特写": "近景特写（非极端微距），保留商品大部分轮廓与辨识部件，浅景深柔焦背景，聚焦同色材质与做工",
    "中景": "商业棚拍/实景中景构图，主体居中偏下留出呼吸感，轮廓光突出立体感",
    "全景": "开阔电影感全景环境构图，主体与场景和谐融合，营造强代入氛围",
    "俯拍": "高角度俯拍（flat-lay）桌面美学陈列构图，层次清晰高级",
}


DEFAULT_STYLE_BIBLE = (
    "全程同一时间段自然光、同一低饱和配色与同一生活空间背景，"
    "统一 35mm 商业胶片镜头色调与景深质感，严禁跨图更换灯光色温或背景风格"
)


def _clean_text(text: str, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())[:limit]


# ---------------- 特写镜头防漂移 ----------------
# 文生图在「微距只拍零件」时看不到商品整体，会按训练集里最常见的同类零件去脑补
# （例如鞋带 + 防滑大底 + 金属鞋眼 ≈ 棕色马丁靴/工装靴），导致特写最容易换款换色。
CLOSEUP_MARKER = "【特写防漂移】"

_COLOR_RE = re.compile(
    r"(米白|奶白|乳白|象牙白|纯白|雪白|米色|奶油|杏色|浅米|浅灰|深灰|炭黑|藏青|"
    r"黑|白|灰|棕|咖啡|焦糖|驼|卡其|褐|粉|红|橙|黄|绿|蓝|紫|银|金)色?"
)
_COLOR_FAMILY: dict[str, tuple[str, ...]] = {
    "light": ("米白", "奶白", "乳白", "象牙白", "纯白", "雪白", "米色", "奶油", "杏", "浅米", "浅灰", "白"),
    "dark": ("黑", "炭", "深灰", "藏青"),
    "brown": ("棕", "咖啡", "焦糖", "驼", "卡其", "褐"),
}
# 特写里最容易把商品“带跑”的词：金属件、冷暖强色光、水珠、亮面材质
_CLOSEUP_DRIFT_SUBS: list[tuple[str, str]] = [
    (r"金属(扣件|鞋扣|鞋眼|眼扣|扣)", r"同色\1"),
    (r"(冷光|冷色调|冷调|蓝调)", "柔和自然光"),
    (r"(暖黄色?|橙黄色?|琥珀色?)(灯光|光线|光)?", "柔和暖白光"),
    (r"[^，。；]*(水珠|水滴|雨滴|水渍)[^，。；]*[，；]?", ""),
    (r"(鞋面|表面)?(的)?防水涂层", "鞋面"),
    (r"(亮面|漆皮|油蜡|抛光)", "哑光"),
    (r"(极致|超)?微距", "近景"),
]
_BROWN_WORDS = r"(?<![禁不非勿成])(棕褐色|棕色|咖啡色|焦糖色|驼色|卡其色|褐色)"
_DARK_WORDS = r"(?<![禁不非勿成])(黑色|深灰色|炭黑色)"


def _primary_color(text: str) -> str:
    m = _COLOR_RE.search(text or "")
    return m.group(0) if m else ""


def _color_family(color: str) -> str:
    for fam, keys in _COLOR_FAMILY.items():
        if any(k in color for k in keys):
            return fam
    return ""


def _harden_closeup_body(body: str, subject_lock: str) -> str:
    """特写镜头专用加固：保留整体轮廓 + 全部件同色 + 剔除易漂移词 + 中性同侧柔光。"""
    if CLOSEUP_MARKER in (body or ""):
        return body
    color = _primary_color(subject_lock)
    family = _color_family(color)

    cleaned = body or ""
    for pattern, repl in _CLOSEUP_DRIFT_SUBS:
        cleaned = re.sub(pattern, repl, cleaned)
    if color:
        if family != "brown":
            cleaned = re.sub(_BROWN_WORDS, f"{color.rstrip('色')}色", cleaned)
        if family != "dark":
            cleaned = re.sub(_DARK_WORDS, f"{color.rstrip('色')}色", cleaned)
    cleaned = _clean_text(cleaned.strip("，。； "), 150)

    color_clause = (
        f"画面中商品主体、绑带/配件、收边与鞋底等全部部件统一为{color.rstrip('色')}色系，"
        "不出现任何其他颜色或其他款式的同类商品，"
        if color
        else "画面中商品所有部件与前后镜头完全同色同款，不出现其他款式的同类商品，"
    )
    return (
        f"{CLOSEUP_MARKER}近景特写同一件商品（非极端微距）：镜头靠近但画面仍保留该商品约三分之二的整体轮廓"
        f"与最具辨识度的部件，禁止只拍单个零件。{color_clause}{cleaned}。"
        "光线为与前后镜头同侧的柔和窗光、中性白平衡，背景为同色系浅色柔焦虚化"
    )


def _compose_locked_prompt(
    subject_lock: str,
    style_bible: str,
    scene_body: str,
    max_len: int = 860,
    camera: str = "",
) -> str:
    """将商品外观 DNA + 统一视觉圣经硬拼接到每一张 Prompt 开头，杜绝文生图跨张漂移。"""
    subj = _clean_text(subject_lock, 180)
    bible = _clean_text(style_bible, 160)
    raw_body = _harden_closeup_body(scene_body, subj) if camera == "特写" else scene_body
    body = _clean_text(raw_body, 420)

    def _join(b: str) -> str:
        parts: list[str] = []
        if subj:
            parts.append(f"【同一件商品外观严格锁定】{subj}")
        if bible:
            parts.append(f"【系列统一场景与影调】{bible}")
        if b:
            parts.append(f"【本镜画面】{b}")
        parts.append(NO_TEXT_SUFFIX)
        return "。".join(parts)

    joined = _join(body)
    if len(joined) <= max_len:
        return joined
    # 超长时优先压缩本镜描写，绝不丢弃商品外观锁定与无文字后缀
    overflow = len(joined) - max_len
    return _join(body[: max(60, len(body) - overflow - 2)])[:max_len]


def reinforce_closeup_prompt(prompt: str) -> str:
    """「重画」旧特写海报时，对已落库的 Prompt 补上特写防漂移加固（幂等）。"""
    text = prompt or ""
    if CLOSEUP_MARKER in text:
        return text
    lock_m = re.search(r"【同一件商品外观严格锁定】(.*?)。【", text)
    bible_m = re.search(r"【系列统一场景与影调】(.*?)。【", text)
    body_m = re.search(r"【本镜画面】(.*?)。商业广告级", text)
    if lock_m and body_m:
        lock, body = lock_m.group(1), body_m.group(1)
    else:
        # 旧格式 Prompt：整体当作本镜描写，主体锁取开头片段
        body = re.split(r"商业广告级", text)[0]
        lock = body[:90]
    bible = bible_m.group(1) if bible_m else DEFAULT_STYLE_BIBLE
    return _compose_locked_prompt(lock, bible, body, camera="特写")


def _build_color_guard(colors: list[str]) -> str:
    """根据识别出的主色，显式写出易漂移的对立色禁令，避免米白被画成黑靴。"""
    joined = "、".join(colors)
    if not joined:
        return ""
    if any(k in joined for k in ("米", "白", "奶油", "杏", "浅")):
        return "严禁变成黑色、深棕色或亮面黑皮"
    if any(k in joined for k in ("黑", "炭", "深灰")):
        return "严禁变成白色、米色或亮彩色"
    if any(k in joined for k in ("粉", "浅蓝", "雾霾蓝", "薄荷")):
        return "严禁变成纯黑色或深棕色"
    return f"严格保持{joined}主色，严禁跨图换色"


async def extract_visual_anchor(
    product_title: str,
    product_description: str = "",
    product_image: str = "",
    facts: list[Any] | None = None,
) -> dict[str, Any]:
    """结合免费视觉模型（glm-4.6v-flash）与商品事实，产出跨海报的硬锁定外观指纹（subjectLock）。"""
    anchor_parts: list[str] = []
    subject_bits: list[str] = []
    color_guard = ""
    if product_title:
        clean_title = _clean_text(product_title, 48)
        anchor_parts.append(f"商品：{clean_title}")
        subject_bits.append(clean_title)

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
                    colors = vision_detail["colors"][:3]
                    color_str = "、".join(colors)
                    parts.append(f"固定主色为{color_str}")
                    subject_bits.append(f"主色{color_str}")
                    color_guard = _build_color_guard(colors)
                if vision_detail.get("material"):
                    mat_str = "、".join(vision_detail["material"][:3])
                    parts.append(f"材质固定为{mat_str}")
                    subject_bits.append(f"材质{mat_str}")
                if vision_detail.get("structure"):
                    struct_str = "、".join(vision_detail["structure"][:3])
                    parts.append(f"结构特征：{struct_str}")
                    subject_bits.append(struct_str)
                if parts:
                    anchor_parts.append("；".join(parts))
            except Exception as exc:  # noqa: BLE001  视觉失败不阻塞生图主流程
                logger.warning("poster visual anchor vision fallback: %s", exc)

    if color_guard:
        subject_bits.append(color_guard)

    if product_description:
        anchor_parts.append(f"简介：{_clean_text(product_description, 100)}")

    fact_texts = []
    for f in facts or []:
        t = str(f.get("text") if isinstance(f, dict) else f).strip()
        if t and not re.search(r"库存|售价|平台|元", t):
            fact_texts.append(t)
    if fact_texts:
        anchor_parts.append("核心卖点：" + "；".join(fact_texts[:3]))

    subject_lock = _clean_text("，".join(b for b in subject_bits if b), 180)
    return {
        "anchorText": "。".join(anchor_parts) or (product_title or "电商商品"),
        "subjectLock": subject_lock or (product_title or "电商商品"),
        "usedVision": bool(vision_detail),
        "visionDetail": vision_detail or {},
    }


def _fallback_poster_specs(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None,
    count: int,
    style: str = "",
    subject_lock: str = "",
) -> list[dict[str, Any]]:
    """无 LLM 或 LLM 波动时的确定性连贯海报策划兜底，每张均硬拼接外观锁定与统一影调。"""
    specs: list[dict[str, Any]] = []
    subj = _clean_text(subject_lock or visual_anchor, 180)
    bible = f"{style.strip()}。{DEFAULT_STYLE_BIBLE}" if style.strip() else DEFAULT_STYLE_BIBLE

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
                prompt = _compose_locked_prompt(subj, bible, f"{visual or title}。{cam_hint}", camera=cam)
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": role,
                        "camera": cam,
                        "title": title[:40],
                        "prompt": prompt,
                        "targetShotId": str(s.get("id") or ""),
                    }
                )
            else:
                slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
                prompt = _compose_locked_prompt(subj, bible, slot["scene_hint"], camera=slot["camera"])
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": slot["role"],
                        "camera": slot["camera"],
                        "title": slot["title"],
                        "prompt": prompt,
                        "targetShotId": "",
                    }
                )
        return specs

    for idx in range(count):
        slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
        prompt = _compose_locked_prompt(
            subj, bible, f"主体为「{product_title}」。{slot['scene_hint']}", camera=slot["camera"]
        )
        specs.append(
            {
                "seq": idx + 1,
                "role": slot["role"],
                "camera": slot["camera"],
                "title": slot["title"],
                "prompt": prompt,
                "targetShotId": "",
            }
        )
    return specs


async def plan_posters_with_meta(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None = None,
    count: int = 5,
    ratio: str = "9:16",
    style: str = "",
    subject_lock: str = "",
) -> dict[str, Any]:
    """策划一组「同一件商品 + 同一视觉世界 + 起承转合故事弧」的商业海报 Prompt 与元信息。"""
    count = max(1, min(int(count or 5), 8))
    base_subject = _clean_text(subject_lock or visual_anchor, 180)
    fallback_bible = f"{style.strip()}。{DEFAULT_STYLE_BIBLE}" if style.strip() else DEFAULT_STYLE_BIBLE
    fallback = _fallback_poster_specs(product_title, visual_anchor, shots, count, style, subject_lock=base_subject)
    if not llm.is_configured():
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 连贯视觉五幕故事",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "posters": fallback,
        }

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
        "你是顶级商业摄影导演与电商短视频美术指导。请为同一款商品策划一组「像同一场实拍大片剪出来的」连贯故事海报 Prompt。\n"
        "最重要铁律（必须 100% 遵守）：\n"
        "1) 必须先锁定 subjectLock（具体颜色名 + 材质 + 鞋型/器型/轮廓 + 标志性结构细节 + 禁止漂移的错误颜色），"
        "全系列 5 张图必须是完全同一件商品，严禁跨图换颜色、换材质、换款式（例如米白色绒面款绝不能在特写或棚拍里变成黑色皮款）；\n"
        "2) 必须先定义 styleBible（统一视觉圣经）：全系列锁定**同一个时间段、同一种主色调、同一组光影方向、同一个连续生活/户外空间家族**"
        "（例如：全程暖阳午后原木玄关与窗边，严禁第1张暖阳客厅、第2张突然跳深灰水泥墙、第3张跳冷光水珠、第4张跳阴天森林）；\n"
        "3) 必须设计一条有起承转合的连续故事线 storyTheme，5 张图按同一天的连续动作衔接（起→承→转→合→尾呼应开篇），"
        "相邻两张景别错开（全景/中景/特写/俯拍）；\n"
        "4) 每条 prompt 只写本镜头的构图、景别、动作、道具和背景衔接细节（70–130 字中文），并在描述里再次点明主色与材质；"
        "系统会自动把 subjectLock 和 styleBible 硬拼接到每条 prompt 开头；\n"
        "5) 严禁要求画面出现任何文字、数字、价格、logo、水印、边框或拼图；\n"
        "6) 「特写」镜头最容易换款：必须写成近景特写而非极端微距，画面要保留商品约三分之二轮廓和最具辨识度的部件"
        "（如白色绒毛领口），每个部件都写明与主色一致；禁止写金属扣件、水珠、冷光、暖黄灯、亮面/漆皮、棕色等会让模型脑补成别款的词；\n"
        "7) 只输出 JSON，不要任何解释。"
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
            f"请按「起→承→转→合→尾」连贯故事弧输出 {count} 张海报，参考槽位：\n"
            f"{json.dumps(slots_hint, ensure_ascii=False)}"
        )

    user_prompt = (
        f"【商品外观锚点】{visual_anchor}\n"
        f"【初始锁定指纹】{base_subject}\n"
        f"【画面比例】{ratio}\n"
        f"{('【期望视觉风格】' + style.strip() + chr(10)) if style.strip() else ''}"
        f"{task_desc}\n\n"
        '输出 JSON：{"storyTheme":"一句话故事主线（≤28字）",'
        '"subjectLock":"精炼不可变商品外观指纹（具体颜色+材质+结构+严禁漂移色，≤90字）",'
        '"styleBible":"全系列统一场景家族+时间段+光源方向+配色+胶片影调（≤90字）",'
        '"posters":[{"seq":1,"role":"首图钩子","camera":"全景","title":"简短剧情标题（≤16字）","prompt":"本镜头具体构图动作与主色材质细节"}]}'
    )

    try:
        data = await llm.chat_json(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.45,
            max_tokens=2048,
        )
        raw_list = data.get("posters") if isinstance(data.get("posters"), list) else []
    except Exception as exc:  # noqa: BLE001
        logger.warning("poster planner LLM failed, using deterministic fallback: %s", exc)
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 连贯视觉五幕故事",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "posters": fallback,
        }

    if not raw_list:
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 连贯视觉五幕故事",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "posters": fallback,
        }

    story_theme = _clean_text(str(data.get("storyTheme") or ""), 48) or f"{_clean_text(product_title, 20)} · 连贯故事"
    locked_subject = _clean_text(str(data.get("subjectLock") or ""), 150) or base_subject
    style_bible = _clean_text(str(data.get("styleBible") or ""), 150) or fallback_bible
    if style.strip() and style.strip() not in style_bible:
        style_bible = _clean_text(f"{style.strip()}，{style_bible}", 160)

    result: list[dict[str, Any]] = []
    for idx in range(count):
        base = fallback[idx]
        item = raw_list[idx] if idx < len(raw_list) and isinstance(raw_list[idx], dict) else {}
        cam = render._normalize_camera(str(item.get("camera") or base["camera"]))
        role = _clean_text(str(item.get("role") or base["role"]), 24) or base["role"]
        title = _clean_text(str(item.get("title") or base["title"]), 36) or base["title"]
        prompt_body = _clean_text(str(item.get("prompt") or ""), 420)
        if not prompt_body:
            full_prompt = base["prompt"]
        else:
            # 强制把 subjectLock + styleBible 硬拼接到每一张 prompt 开头，杜绝第2~5张换款式换影调
            full_prompt = _compose_locked_prompt(locked_subject, style_bible, prompt_body, camera=cam)
        result.append(
            {
                "seq": idx + 1,
                "role": role,
                "camera": cam,
                "title": title,
                "prompt": full_prompt,
                "targetShotId": base.get("targetShotId", ""),
            }
        )
    return {
        "storyTheme": story_theme,
        "styleBible": style_bible,
        "subjectLock": locked_subject,
        "posters": result,
    }


async def plan_posters(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None = None,
    count: int = 5,
    ratio: str = "9:16",
    style: str = "",
) -> list[dict[str, Any]]:
    """兼容旧调用签名：返回海报列表，内部已升级为连贯故事弧 + 硬锁定外观 DNA。"""
    meta = await plan_posters_with_meta(
        product_title=product_title,
        visual_anchor=visual_anchor,
        shots=shots,
        count=count,
        ratio=ratio,
        style=style,
    )
    return meta["posters"]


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
