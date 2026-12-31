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

# 高级产品设计 5 大创意视角骨架（仅作无 LLM 时的确定性兜底；有 LLM 时由首席产品设计师按商品专属定制）
DEFAULT_POSTER_SLOTS: list[dict[str, str]] = [
    {
        "role": "品牌视觉大片",
        "camera": "全景",
        "title": "极简美学 质感而生",
        "scene_hint": "国际大牌旗舰广告级艺术静物布景，契合该商品调性的低饱和莫兰迪或大地色建筑几何光影空间，侧面斜射柔和百叶窗影与通透漫射主光，商品以微仰或侧45度雕塑感姿态稳立于质感台面，画面上方预留大片干净空气感负空间",
    },
    {
        "role": "核心优势视觉化",
        "camera": "特写",
        "title": "精工材质 触感即见",
        "scene_hint": "将产品最核心的材质与功能优势具象化呈现（如真实纤手轻触按压呈现柔和形变、微距材质肌理与光线反射、极简悬浮层次或柔和气流光晕），莱卡中画幅微距景深与精致侧逆轮廓光",
    },
    {
        "role": "理想生活实景",
        "camera": "中景",
        "title": "日常片刻 温柔以待",
        "scene_hint": "电影胶片感的高审美真实使用空间（贴合本品真实使用环境与目标人群），温暖自然窗光与柔和空气光斑，真实人物优雅自然互动或克制点缀高级生活道具，情绪治愈高级",
    },
    {
        "role": "人体工学解构",
        "camera": "中景",
        "title": "恰到好处 细节见真",
        "scene_hint": "工业设计画册级侧45度视角展示商品独特结构曲线与人体工学比例，柔和渐变浅灰或暖米色高级影棚背景，精准轮廓光勾勒每一道弧面与收边工艺",
    },
    {
        "role": "画册美学陈列",
        "camera": "俯拍",
        "title": "克制留白 格调之选",
        "scene_hint": "极简杂志编辑风高角度美学构图，低饱和高级同色系材质托底与自然柔软阴影，大面积呼吸感负空间衬托商品本体的设计美感",
    },
    {
        "role": "多维场景延伸",
        "camera": "中景",
        "title": "随心随行 轻盈相伴",
        "scene_hint": "贴合本品便携或延伸使用场景的清新高级自然实景，柔和自然漫射光与浅景深虚化，干净克制无杂物",
    },
]

NO_TEXT_SUFFIX = "85mm商业静物实拍摄影，电影级自然光影与真实接触投影，浅景深，画面干净纯净。"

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
    """特写镜头柔和清洗：剔除易引发金属/水珠/极端微距跑偏的词，绝不拼任何品类无关词（如鞋底/绑带）。"""
    cleaned = body or ""
    for pattern, repl in _CLOSEUP_DRIFT_SUBS:
        cleaned = re.sub(pattern, repl, cleaned)
    cleaned = _clean_text(cleaned.strip("，。； "), 150)
    return f"近景特写完整呈现商品核心轮廓与细腻材质肌理，{cleaned}，柔和侧窗光与浅景深柔焦背景"


def _compose_locked_prompt(
    subject_lock: str,
    style_bible: str,
    scene_body: str,
    max_len: int = 240,
    camera: str = "",
) -> str:
    """生成短而狠的纯摄影视觉 Prompt（60–180 字）：零方括号标签、零百分比、零冗长否定词。"""
    raw_body = _harden_closeup_body(scene_body, subject_lock) if camera == "特写" else (scene_body or "")
    # 剥离可能残存的机器排版术语与百分比（防止生图模型被误导画字）
    cleaned_body = re.sub(r"【[^】]{1,24}】", "", raw_body)
    cleaned_body = re.sub(r"(上方|底部|顶部|下方)?留白\s*\d+%[^，。；]*[，。；]?", "", cleaned_body)
    cleaned_body = re.sub(r"(叠加|预留|放置)(大?标题|副标题|文字|参数卡|卖点卡)[^，。；]*[，。；]?", "", cleaned_body)
    cleaned_body = _clean_text(cleaned_body.strip("，。； "), 165)

    parts: list[str] = []
    if cleaned_body:
        parts.append(cleaned_body)
    if style_bible and len(cleaned_body) < 110:
        clean_bible = _clean_text(re.sub(r"【[^】]{1,24}】", "", style_bible), 60)
        if clean_bible:
            parts.append(clean_bible)
    parts.append(NO_TEXT_SUFFIX)
    return "，".join(p.strip("，。； ") for p in parts if p and p.strip())[:max_len]


def reinforce_closeup_prompt(prompt: str) -> str:
    """重画特写海报时的轻量化清洗（保持纯摄影视觉风格）。"""
    text = re.sub(r"【[^】]{1,24}】", "", prompt or "").strip()
    return _compose_locked_prompt("", "", text, camera="特写")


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


_PAIN_HOOK_KEYWORDS = (
    "趴在桌上", "趴桌", "手臂当枕", "胳膊当枕", "手麻", "脖子酸", "压出红印",
    "脖子弯曲", "头歪向一侧", "越睡越累", "普通手臂", "没有用", "没用", "之前",
    "烦恼", "痛点", "尴尬", "不舒服", "表情不适", "皱眉",
)
_PRODUCT_SHOW_KEYWORDS = (
    "使用", "展示", "拿着", "手持", "拿起", "放入", "佩戴", "穿上", "贴合",
    "按压", "回弹", "特写", "材质", "细节", "产品", "这款", "神器", "同款",
    "枕头", "抱枕", "趴睡枕",
)


def _shot_needs_product(
    visual: str,
    narration: str,
    product_title: str = "",
    seq: int = 1,
) -> bool:
    """判断该视频分镜是否应出现商品主体。

    痛点引入镜（如第 1/2 镜写「员工直接趴硬桌手麻脖子酸、手臂压出红印」）如果强行塞商品参考图，
    图像编辑模型会把一个大商品硬贴在画面中间，导致画不对口播剧情。
    """
    text = f"{visual or ''} {narration or ''}"
    # 明确写到痛点/对比旧方式，且未提及本商品或使用动作 → 不传商品图，专注画真实痛点人物
    has_pain = any(k in text for k in _PAIN_HOOK_KEYWORDS)
    mentions_product = any(
        k in text for k in ("这款", "使用", "产品展示", "特写枕头", "手按压", "脸部贴合", "贴合枕头", "拿起", "手持")
    )
    if seq <= 2 and has_pain and not mentions_product:
        return False
    return True


def _compose_storyboard_prompt(
    subject_lock: str,
    style_bible: str,
    scene_body: str,
    camera: str = "中景",
    needs_product: bool = True,
) -> str:
    """分镜剧情图专用 Prompt：聚焦真实人物表演、生活场景与商品自然互动，不做白底静物海报。"""
    body = (scene_body or "").strip()
    cam_hint = CAMERA_STYLE_HINT.get(render._normalize_camera(camera), CAMERA_STYLE_HINT["中景"])
    if not needs_product:
        parts = [
            f"真实电商宣传片电影感剧照（无商品静物展示）：{body}",
            f"统一视觉环境与光影：{style_bible}",
            f"景别与拍摄：{cam_hint}",
            "真实亚洲人物出镜、自然生动的肢体动作与表情、电影级自然光影与真实生活质感",
            "画面中绝不出现任何文字、字幕、水印、价格标签、电商排版或边框",
        ]
        return "；".join(p.strip("。；; ") for p in parts if p and p.strip())[:780]

    parts = [
        f"真实电商宣传片真人互动剧照：{body}",
        f"画面中出现的商品必须严格符合同款外观（彻底去除参考图原有白底与自带文字）：{subject_lock}",
        f"统一视觉环境与光影：{style_bible}",
        f"景别与拍摄：{cam_hint}",
        "真实人物与商品自然互动（不要把商品孤零零摆在黑底或白底棚拍桌上），自然生活光影、真实皮肤与材质质感",
        "画面中绝不出现任何文字、字幕、价格标签、logo、水印、拼图或边框",
    ]
    return "；".join(p.strip("。；; ") for p in parts if p and p.strip())[:780]


def _clean_phrase(text: str, limit: int) -> str:
    """清理文案并防止拦腰截断半个词（超限时优先在标点/空格边界截断）。"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= limit:
        return s
    for sep in (" · ", "·", "，", "、", " "):
        if sep in s:
            parts = [p.strip() for p in s.split(sep) if p.strip()]
            acc = ""
            for p in parts:
                cand = f"{acc}{sep}{p}" if acc else p
                if len(cand) <= limit:
                    acc = cand
                else:
                    break
            if acc:
                return acc
    return s[:limit]


def _pick_solid_font_color(typography_tone: str, scene_body: str, color_palette: str) -> str:
    """根据画面明暗给出唯一、明确的纯色实心字色，绝不写二选一条件句，避免亮背景配浅色描边字。"""
    t = _clean_text(typography_tone or "", 24)
    # 剔除条件句式的模糊描述
    if t and not any(k in t for k in ("浅底", "深底", "浅背景", "深背景", "或者", "或")):
        return t
    joined = f"{scene_body or ''} {color_palette or ''}"
    is_dark = any(k in joined for k in ("暗调", "深灰背景", "黑金", "深夜", "暗夜", "深色影棚", "炭黑背景"))
    if is_dark:
        return "纯净象牙白"
    return "高对比纯正深炭灰"


def _compose_clean_photo_prompt(
    subject_lock: str,
    scene_body: str,
    color_palette: str = "",
) -> str:
    """精简 140-190 字纯摄影无字大片 Prompt（专为 Qwen-Image-Edit 设计，防止长文注意力稀释与乱码文字）。"""
    phys = _clean_text(re.sub(r"【[^】]{1,24}】", "", subject_lock or ""), 64)
    scene = _clean_text(re.sub(r"【[^】]{1,24}】", "", scene_body or ""), 110)
    palette = _clean_text(color_palette or "", 28)
    parts = [
        "高端极简商业广告摄影，彻底去除参考图原有的所有促销文字、贴纸、角标、logo与底栏，仅保留原图中的商品本体并严格保持相同数量、颜色、造型与材质细节",
        f"（{phys}）" if phys else "",
        f"。场景与光影：{scene}。" if scene else "。置于高级极简建筑光影空间台面，自然柔和侧光与真实投影。",
        f"整体影调：{palette}。" if palette else "",
        "构图居中略偏下，画面上方留出大片干净柔和的纯色空气感背景空间，底部干净整洁；画面绝对纯净，严禁出现任何文字、数字、字母、标签或水印。8K超清商业摄影。",
    ]
    return "".join(parts)[:240]


def _compose_flagship_poster_prompt(
    subject_lock: str,
    scene_body: str,
    *,
    title: str,
    subtitle: str = "",
    badges: list[str] | None = None,
    layout_style: str = "editorial_serif",
    color_palette: str = "",
    typography_tone: str = "",
) -> str:
    """纯中文高级产品设计海报 Prompt（省 Token、零英文混杂、绝不截断文字、纯色扁平无描边锐利排版）。"""
    phys = _clean_text(re.sub(r"【[^】]{1,24}】", "", subject_lock or ""), 90)
    scene = _clean_text(re.sub(r"【[^】]{1,24}】", "", scene_body or ""), 190)
    # 放宽标题/副标题/卖点字数上限并按词组边界防断字，彻底杜绝半句话截断
    t_main = _clean_phrase(title or "极简质感好物", 16)
    t_sub = _clean_phrase(subtitle or "", 28)
    clean_badges = [_clean_phrase(b, 12) for b in (badges or []) if _clean_phrase(b, 12)][:3]
    palette_hint = _clean_text(color_palette, 36)
    font_color = _pick_solid_font_color(typography_tone, scene, palette_hint)

    # 归一化 4 种高阶平面设计版式（兼容旧参数）
    style_key = (layout_style or "editorial_serif").strip().lower()
    alias = {
        "pills": "flagship_pills",
        "top_pills": "flagship_pills",
        "line": "editorial_serif",
        "top_minimal": "editorial_serif",
        "left_editorial": "swiss_left",
        "clean_detail": "minimal_gallery",
    }
    style_key = alias.get(style_key, style_key)
    if style_key not in {"editorial_serif", "swiss_left", "minimal_gallery", "flagship_pills"}:
        style_key = "editorial_serif"

    parts = [
        "制作一张国际一线大牌旗舰级商业产品设计海报（无印良品、亚朵星球、Apple级极简高级审美，非廉价促销图）。",
        "彻底去除参考图原有的所有促销文字、贴纸、角标、logo与底栏，仅保留商品本体；"
        + (f"严格锁定商品真实外观、颜色、材质、轮廓与比例（{phys}）。" if phys else ""),
        f"画面场景与商业摄影：{scene}。"
        + (f"整体配色：{palette_hint}。" if palette_hint else "")
        + "中画幅商业实拍质感，自然柔和立体光影与真实接触投影，画面上方与底部背景柔和干净无杂乱高亮条纹，预留充裕留白区放置文字且绝不遮挡商品主体。",
    ]

    flat_font_rule = (
        f"精准中文排版规范：全程使用{font_color}纯色扁平实心字体，字号醒目、笔画清晰锐利，严禁白色描边、黑边、外发光、投影或立体浮雕效果；"
        "画面仅呈现以下明确指定的中文文案，严禁额外脑补多余小字、多余装饰胶囊、乱码或无意义英文，每个汉字必须完整准确。"
    )

    if style_key == "swiss_left":
        typo = (
            f"{flat_font_rule}采用瑞士极简杂志左对齐构图：画面左上方留足边距左对齐排版大号清晰主标题 '{t_main}'"
            + (f"，下方适度行距排布清晰中号副标题 '{t_sub}'" if t_sub else "")
            + "；"
        )
        if clean_badges:
            tag_line = " · ".join(_clean_phrase(b, 8) for b in clean_badges)
            typo += f"标题下方以清晰易读字号单行排布核心卖点 '{tag_line}'。"
        parts.append(typo)
    elif style_key == "minimal_gallery":
        typo = (
            f"{flat_font_rule}采用高端工业设计画册排版：画面上方留足边距居中排版大号雅致主标题 '{t_main}'"
            + (f"，下方排布清晰中号副标题 '{t_sub}'" if t_sub else "")
            + "；"
        )
        if clean_badges:
            line_txt = " · ".join(_clean_phrase(b, 8) for b in clean_badges)
            typo += f"画面底部柔和干净留白区居中以清晰大气字号排布单行核心卖点 '{line_txt}'，绝不画模糊小字。"
        parts.append(typo)
    elif style_key == "flagship_pills":
        typo = (
            f"{flat_font_rule}采用大牌旗舰主图居中排版：画面上方留足边距居中排版醒目大号无衬线主标题 '{t_main}'"
            + (f"，下方排布清晰中号副标题 '{t_sub}'" if t_sub else "")
            + "；"
        )
        if clean_badges:
            line_txt = "  |  ".join(_clean_phrase(b, 8) for b in clean_badges)
            typo += f"画面底部干净留白区居中以清晰大气的无衬线大字单行排布三项核心卖点 '{line_txt}'（不画密集小胶囊框，确保每个汉字锐利清晰）。"
        parts.append(typo)
    else:
        typo = (
            f"{flat_font_rule}采用高端品牌封面居中排版：画面上方干净留白区居中排版大号现代雅致衬线体主标题 '{t_main}'"
            + (f"，下方适度行距排布清晰中号无衬线副标题 '{t_sub}'" if t_sub else "")
            + "；"
        )
        if clean_badges:
            line_txt = " · ".join(_clean_phrase(b, 8) for b in clean_badges)
            typo += f"画面底部安全区以清晰大气字号排布产品核心优势 '{line_txt}'。"
        parts.append(typo)

    parts.append("8K超高清商业广告摄影，构图克制高级，字距舒展，画面纯净。")
    return "".join(parts)[:920]


def _fallback_poster_specs(
    product_title: str,
    visual_anchor: str,
    shots: list[dict[str, Any]] | None,
    count: int,
    style: str = "",
    subject_lock: str = "",
    native_typography: bool = False,
) -> list[dict[str, Any]]:
    """无 LLM 或 LLM 波动时的确定性策划兜底：分镜模式走真人剧情剧照，海报模式走旗舰商业海报。"""
    specs: list[dict[str, Any]] = []
    subj = _clean_text(subject_lock or visual_anchor, 120)
    bible = f"{style.strip()}。{DEFAULT_STYLE_BIBLE}" if style.strip() else DEFAULT_STYLE_BIBLE

    if shots:
        chosen_shots = shots[:count]
        for idx in range(count):
            if idx < len(chosen_shots):
                s = chosen_shots[idx]
                seq_num = int(s.get("seq") or (idx + 1))
                cam = render._normalize_camera(str(s.get("camera") or "中景"))
                visual = _clean_text(str(s.get("visual") or ""), 160)
                narration = _clean_text(str(s.get("narration") or ""), 60)
                caption = _clean_text(str(s.get("caption") or narration), 30)
                role = f"镜{seq_num}剧照"
                title = caption or f"第 {idx + 1} 镜·{cam}剧照"
                needs_prod = _shot_needs_product(visual, narration, product_title, seq=seq_num)
                scene_desc = visual or f"真实人物演示场景：{title}"
                if narration:
                    scene_desc = f"{scene_desc}（对应口播氛围：{narration}）"
                prompt = _compose_storyboard_prompt(
                    subj, bible, scene_desc, camera=cam, needs_product=needs_prod
                )
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": role,
                        "camera": cam,
                        "title": title[:40],
                        "prompt": prompt,
                        "targetShotId": str(s.get("id") or ""),
                        "needsProduct": needs_prod,
                        "sceneMode": "storyboard",
                    }
                )
            else:
                slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
                prompt = _compose_storyboard_prompt(
                    subj, bible, slot["scene_hint"], camera=slot["camera"], needs_product=True
                )
                specs.append(
                    {
                        "seq": idx + 1,
                        "role": slot["role"],
                        "camera": slot["camera"],
                        "title": slot["title"],
                        "prompt": prompt,
                        "targetShotId": "",
                        "needsProduct": True,
                        "sceneMode": "storyboard",
                    }
                )
        return specs

    fallback_layouts = ("editorial_serif", "minimal_gallery", "swiss_left", "flagship_pills", "editorial_serif")
    for idx in range(count):
        slot = DEFAULT_POSTER_SLOTS[idx % len(DEFAULT_POSTER_SLOTS)]
        if native_typography:
            prompt = _compose_flagship_poster_prompt(
                subj,
                f"围绕「{_clean_text(product_title, 24)}」的真实品类与材质特点设计专属场景：{slot['scene_hint']}",
                title=slot["title"],
                subtitle="匠心结构 · 细腻质感体验",
                badges=["人体工学", "细腻材质", "高级质感"],
                layout_style=fallback_layouts[idx % len(fallback_layouts)],
            )
        else:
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
                "needsProduct": True,
                "sceneMode": "poster",
                "nativeTypography": native_typography,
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
    native_typography: bool = False,
    rag_context: str = "",
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """策划一组高级产品设计商业海报或真人分镜剧照 Prompt（优先 Qwen4-Max 免费多模态看图策划）。"""
    from app.config import settings as _cfg
    from app.services import shot_writer as _sw

    count = max(1, min(int(count or 5), 8))
    base_subject = _clean_text(subject_lock or visual_anchor, 180)
    fallback_bible = f"{style.strip()}。{DEFAULT_STYLE_BIBLE}" if style.strip() else DEFAULT_STYLE_BIBLE
    fallback = _fallback_poster_specs(
        product_title,
        visual_anchor,
        shots,
        count,
        style,
        subject_lock=base_subject,
        native_typography=(native_typography and not shots),
    )
    if not llm.is_configured() and not _cfg.dashscope_llm_configured:
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 品牌视觉企划",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "productInsights": [],
            "plannerModel": "fallback",
            "posters": fallback,
        }

    shot_summary = []
    inherited_bible: dict[str, str] = {}
    if shots:
        for s in shots[:count]:
            p_obj = s.get("params") if isinstance(s.get("params"), dict) else {}
            cont = p_obj.get("continuity") if isinstance(p_obj.get("continuity"), dict) else {}
            if not inherited_bible and any(
                cont.get(k) for k in ("characterAnchor", "sceneAnchor", "realismStyle")
            ):
                inherited_bible = {
                    "characterAnchor": str(cont.get("characterAnchor") or ""),
                    "sceneAnchor": str(cont.get("sceneAnchor") or ""),
                    "realismStyle": str(cont.get("realismStyle") or ""),
                    "storyArc": str(cont.get("storyArc") or ""),
                }
            shot_summary.append(
                {
                    "seq": s.get("seq"),
                    "camera": render._normalize_camera(str(s.get("camera") or "中景")),
                    "visual": _clean_text(str(s.get("visual") or ""), 200),
                    "narration": _clean_text(str(s.get("narration") or ""), 45),
                    "needsProduct": cont.get("needsProduct") if isinstance(cont.get("needsProduct"), bool) else None,
                    "bridge": _clean_text(str(cont.get("bridge") or ""), 60),
                }
            )

    is_storyboard = bool(shot_summary)
    if is_storyboard:
        sys_prompt = (
            "你是顶级商业广告片导演与分镜摄影指导。请严格按照给定视频分镜脚本（每一镜的 visual 画面描述与 narration 口播），"
            "策划一组「真实人物出镜配合的宣传片分镜首帧剧照」Prompt（供后续图生视频模型生成真实动态广告片）。\n"
            "绝对铁律（必须 100% 遵守）：\n"
            "1) **逐镜严格对齐分镜画面与口播**：镜头 1 写什么人、什么场景、什么动作和情绪，Prompt 就必须画什么，严禁忽略分镜脚本去画孤零零的静物商品图；\n"
            "2) **痛点/未出场镜头不硬塞商品**：如果某一镜是痛点引入（如员工趴硬桌手麻脖子酸、还没拿出产品），必须设 needsProduct=false，只画真实人物和痛点场景，绝不强行把商品塞进画面；\n"
            "3) **使用/推荐镜头必须有人物自然互动**：凡是展示使用效果、手感回弹、微笑推荐的镜头（needsProduct=true），必须描绘真实亚洲模特/白领自然手持、贴合或使用该商品的具体动作与表情，绝不把商品孤零零放黑底或白底桌上；\n"
            "4) 全系列锁定同一位主角形象（年龄、发型、穿搭）和同一个真实连续生活/办公场景（styleBible），像同一支实拍广告片剪出的连续镜头；\n"
            "5) 每条 prompt 用 80–140 字中文写清人物动作、表情、景别、光影、环境道具及与商品的互动细节；\n"
            "6) 严禁要求画面出现任何文字、字幕、数字、价格、logo、水印、边框或拼图；\n"
            "7) 只输出 JSON，不要任何解释。"
        )
        bible_lock_hint = ""
        if inherited_bible:
            bible_lock_hint = (
                f"\n【必须 100% 沿用的全片导演视觉圣经（严禁改人/改衣服/改场景）】\n"
                f"- 固定主角：{inherited_bible.get('characterAnchor') or '统一自然亚洲主角'}\n"
                f"- 固定实拍场景与光影：{inherited_bible.get('sceneAnchor') or '统一自然生活/办公场景'}\n"
                f"- 真实摄影质感：{inherited_bible.get('realismStyle') or '35mm自然光胶片实拍，严禁AI塑料磨皮感'}\n"
            )
        task_desc = (
            f"当前已有专业导演分镜脚本，请严格 1:1 对齐以下 {len(shot_summary)} 个镜头（共输出 {count} 张电影级真人实拍首帧剧照）：\n"
            f"{json.dumps(shot_summary, ensure_ascii=False)}"
            f"{bible_lock_hint}"
        )
        schema_hint = (
            '输出 JSON：{"storyTheme":"一句话宣传片剧情主线（≤28字）",'
            '"subjectLock":"商品核心外观指纹（具体颜色+材质+结构，≤80字）",'
            '"styleBible":"全片统一主角形象+真实拍摄场景+光线影调（≤90字）",'
            '"posters":[{"seq":1,"role":"镜1剧照","camera":"中景","title":"简短镜头标题（≤16字）","needsProduct":false,"prompt":"严格对应本镜 visual/narration 的真实人物互动电影剧照描述"}]}'
        )
    elif native_typography:
        sys_prompt = (
            "你是一位拥有 15 年经验的国际一线首席产品视觉设计师与商业广告美术总监（曾服务 Apple、无印良品、亚朵星球、蕉内、戴森、Pentagram 风格团队）。\n"
            "你的使命是：彻底告别廉价淘宝/1688 详情页味，针对眼前这件具体商品，**先像真正的工业产品设计师一样深度剖析它的结构、材质、使用痛点与核心优势**，再量身打造一套 **Behance / 大牌旗舰发布会水准的高级 AI 产品设计海报方案**。\n\n"
            "【顶级产品设计 6 大硬标准（必须 100% 达到）】：\n"
            "1) **深度挖掘真实产品优势（productInsights）**：\n"
            "   - 从商品的外观结构、材质、形态和使用情境出发，提炼 3 条真正有说服力的硬核产品优势（如午睡枕的「中空环抱不压臂」「慢回弹记忆棉承托」「透气凉感面料」；保温杯的「316L内胆长效锁温」「杯盖秒变分享杯」「轻量化便携」；耳机的主动降噪/轻盈贴耳等）；\n"
            "   - **零廉价词禁令**：文案中绝对禁止出现「神器」「伴侣」「爆款」「网红」「严选」「优选」「闭眼冲」「必备」「学生党优选」「库存」「1688」等低端淘宝词汇！标题必须有大牌溢价感与诗意克制感（例如「把云朵搬上工位」「3秒慢回弹 · 颈椎零压感」「中空环抱 · 午休不压臂」「冰感亲肤 · 醒来无压痕」）。\n"
            "2) **每张海报彻底拉开构图机位与商品姿态（严禁 3 张同角度大头照贴图！）**：\n"
            "   - 绝不能把商品死板地正正面摆在画面正中央贴 3 张不同桌子！\n"
            "   - 你必须像拍品牌年度 Campaign 一样规划**截然不同的视觉创意与机位**：\n"
            "     • **Hero 品牌美学大片**：极简高级建筑光影/艺术静物雕塑感/大幅高级负空间，侧45°或微仰展现产品优雅几何轮廓与品牌格调；\n"
            "     • **核心优势视觉化大片（把看不见的卖点画出来！）**：例如真实纤手轻按展现慢回弹形变与材质微距肌理、清凉透光薄纱微风/细腻水汽隐喻透气或锁温、结构线条光影解构等，让人一眼秒懂它为什么好用；\n"
            "     • **高审美理想生活场景大片**：电影胶片级真实使用氛围（如真实亚洲人物优雅舒适侧趴小憩/手持使用，或高格调光影生活角落），柔和空气感与故事张力，让人产生向往感；\n"
            "     • 若张数 ≥ 4，继续延展 **工艺细节微距画册** 与 **极简高奢美学陈列**。\n"
            "3) **国际级配色与光影美学（colorPalette & prompt）**：\n"
            "   - 为当前商品定制专属高级低饱和色系（如莫兰迪鼠尾草绿+暖米白、深岩灰+琥珀暖金、奶油燕麦+温润橡木等）；\n"
            "   - `prompt` 写 **80–140 字极具画面张力的专业商业美术指导描述**（明确机位角度、商品摆放/互动姿态、空间材质、精准自然光/百叶窗影/轮廓光方向、极克制高级陪衬元素、莱卡中画幅景深与空气感，确保正面光线柔和清晰还原商品真实色彩，绝不发黑吞掉商品，绝不写「留白30%」「方括号」「禁止xxx」）。\n"
            "4) **平面排版大师级审美品控与高对比清晰文字（layoutStyle & typographyTone）**：\n"
            "   - **绝不允许浅色字压在亮背景上或出现廉价描边/发光字！**\n"
            "   - `typographyTone` 必须根据这张图的实际背景明暗只给**唯一明确的纯色字色**：亮色/白墙/窗光背景必须写「深炭灰」或「深橄榄棕」或「深墨绿」；只有深暗背景才写「纯净象牙白」；\n"
            "   - 画面顶部放文字的区域必须保持柔和干净单色调留白（避免百叶窗强白条纹直接穿过标题导致看不清字）；\n"
            "   - 为每张图错开搭配 4 种高端版式：`\"flagship_pills\"`（大牌主图居中标题+底部三枚完整核心卖点胶囊）、`\"swiss_left\"`（杂志风左上左对齐+结构参数条）、`\"editorial_serif\"`（品牌封面雅致衬线+底部核心体验行）、`\"minimal_gallery\"`（工业设计画册克制排版+工艺卖点行）。\n"
            "5) **商品介绍要全面、文案必须完整精炼**：\n"
            "   - 整组海报分工清晰、合起来把商品完整讲透：**第 1 张讲清商品核心定位与三大核心优势全览，第 2 张讲透核心材质与物理结构工艺，第 3 张讲清真实使用场景与痛点解决体验**（更多张数继续补充细节与适用人群）；\n"
            "   - `title` 严格 **6–10 个完整汉字**（中间不要硬塞 `·`，可用空格分隔或一句完整金句，绝不写残句）；\n"
            "   - `subtitle` 严格 **12–22 个完整汉字**，把具体材质、结构或适用场景讲全面清楚；\n"
            "   - `badges` 严格 **3 个、每个 4–8 字**，覆盖材质、结构、体验/场景三大维度，让消费者一眼看懂全部产品优势。\n"
            "6) 严守广告法（不用「最/第一/顶级/国家级」），不编造未给出的具体数字认证；只输出标准 JSON，不要任何解释。"
        )
        task_desc = (
            f"请作为首席品牌视觉与工业产品设计师，深度挖掘「{_clean_text(product_title, 48)}」的真实结构与核心优势，"
            f"为其量身定制 {count} 张**机位姿态各异、商品介绍全面透彻、文字清晰锐利高级**的商业宣传海报方案："
        )
        schema_hint = (
            '输出 JSON：{"storyTheme":"品牌级核心传播主张（≤18字，禁止淘宝廉价词）",'
            '"subjectLock":"精确物理外观指纹（颜色+材质+轮廓+标志部件，45-85字）",'
            '"styleBible":"全套海报专属品牌美学定位与高级低饱和影调（≤55字）",'
            '"productInsights":["真实核心优势1（8-16字）","真实核心优势2（8-16字）","真实核心优势3（8-16字）"],'
            '"posters":[{"seq":1,"role":"4-6字创意视角名","camera":"全景/中景/特写/俯拍",'
            '"title":"6-10字完整品牌级主标题（禁用神器/伴侣/爆款，不加多余符号）",'
            '"subtitle":"12-22字全面精准的商品优势与场景说明",'
            '"badges":["4-8字材质/工艺优势","4-8字结构/功能优势","4-8字体验/场景优势"],'
            '"layoutStyle":"flagship_pills | swiss_left | editorial_serif | minimal_gallery",'
            '"colorPalette":"本图低饱和高级配色方案（12-25字）",'
            '"typographyTone":"唯一明确的高对比纯色字色（亮背景写深炭灰/深墨绿/深暖棕，暗背景写纯净象牙白）",'
            '"prompt":"80-130字纯中文专业美术指导描述（写清独特机位角度、商品姿态或人物/手部自然互动、高级场景光影，并确保顶部文字区背景干净柔和不杂乱）"}]}'
        )
    else:
        sys_prompt = (
            "你是国际一线品牌的首席商业静物与工业产品视觉设计师。"
            "请深度挖掘眼前这件商品的真实材质、结构与核心优势，为其策划一组高审美、机位各异的高级商业摄影大片 Prompt。\n"
            "绝对美学铁律（必须 100% 遵守）：\n"
            "1) **深度契合本品真实品类与优势，拒绝跨品类硬套模板，拒绝 3 张同一角度贴图**：每张设计截然不同的拍摄机位、光影质感与视觉创意；\n"
            "2) **短而高级的商业摄影美术指导**：每条 prompt 严格控制在 **70–120 字纯正向中文摄影描述**，写清高级低饱和空间、自然光影/建筑光斑、商品姿态或手部/人物自然互动、莱卡中画幅景深与空气感，绝不写「留白30%」「方括号」「禁止xxx」等工程废话；\n"
            "3) `title` 写 6–8 字极具品牌溢价感的高级主标题（禁用「神器」「伴侣」「爆款」等廉价淘宝词）；\n"
            "4) 只输出 JSON，不要任何解释。"
        )
        task_desc = (
            f"请作为首席产品视觉设计师，围绕「{_clean_text(product_title, 48)}」的真实优势，"
            f"策划 {count} 张视角与创意各异的高级商业摄影底图："
        )
        schema_hint = (
            '输出 JSON：{"storyTheme":"品牌级核心传播主张（≤18字）",'
            '"subjectLock":"精炼商品核心外观（≤50字）",'
            '"styleBible":"全系列商业摄影高级美学定位（≤50字）",'
            '"productInsights":["核心优势1","核心优势2","核心优势3"],'
            '"posters":[{"seq":1,"role":"4-6字创意视角名","camera":"全景/中景/特写/俯拍","title":"6-8字品牌级主标题","prompt":"70-120字专业商业摄影美术指导描写"}]}'
        )

    vision_prefix = "【已附商品实拍原图】请先仔细观察图片中商品的真实配色、材质纹理与独特结构，再据实策划最贴合本品的设计海报！\n" if reference_image_bytes else ""
    user_prompt = (
        f"{vision_prefix}"
        f"【商品真实信息与视觉锚点】{visual_anchor}\n"
        f"【商品物理外观锁定】{base_subject}\n"
        f"【海报画幅比例】{ratio}\n"
        f"{('【客户补充设计风格方向】' + style.strip() + chr(10)) if style.strip() else ''}"
        f"{task_desc}\n\n"
        f"{schema_hint}"
    )

    planner_model = ""
    try:
        data, planner_model = await _sw.call_qwen_director_json(
            sys_prompt,
            user_prompt,
            image_bytes=reference_image_bytes,
            image_mime=reference_mime,
            temperature=0.45,
            max_tokens=2048,
        )
        raw_list = data.get("posters") if isinstance(data.get("posters"), list) else []
    except Exception as exc:  # noqa: BLE001
        logger.warning("poster planner LLM failed, using deterministic fallback: %s", exc)
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 品牌视觉企划",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "productInsights": [],
            "plannerModel": "fallback",
            "posters": fallback,
        }

    if not raw_list:
        return {
            "storyTheme": f"{_clean_text(product_title, 20)} · 品牌视觉企划",
            "styleBible": fallback_bible,
            "subjectLock": base_subject,
            "productInsights": [],
            "plannerModel": planner_model or "fallback",
            "posters": fallback,
        }

    story_theme = _clean_text(str(data.get("storyTheme") or ""), 48) or f"{_clean_text(product_title, 20)} · 品牌视觉企划"
    locked_subject = _clean_text(str(data.get("subjectLock") or ""), 150) or base_subject
    style_bible = _clean_text(str(data.get("styleBible") or ""), 150) or fallback_bible
    raw_insights = data.get("productInsights") if isinstance(data.get("productInsights"), list) else []
    product_insights = [_clean_text(str(x), 26) for x in raw_insights if _clean_text(str(x), 26)][:4]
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
        needs_prod = item.get("needsProduct")
        if not isinstance(needs_prod, bool):
            needs_prod = bool(base.get("needsProduct", True))
        sub_txt = ""
        spec_badges: list[str] = []
        layout_st = "flagship_pills"
        clean_photo_prompt = ""
        if not prompt_body:
            full_prompt = base["prompt"]
            clean_photo_prompt = _compose_clean_photo_prompt(locked_subject, base["prompt"])
        elif is_storyboard:
            full_prompt = _compose_storyboard_prompt(
                locked_subject, style_bible, prompt_body, camera=cam, needs_product=needs_prod
            )
        elif native_typography:
            raw_badges = item.get("badges") if isinstance(item.get("badges"), list) else []
            spec_badges = [_clean_phrase(str(b).strip(), 9) for b in raw_badges if str(b).strip()][:3]
            sub_txt = _clean_phrase(str(item.get("subtitle") or story_theme), 26)
            default_layouts = ("flagship_pills", "editorial_serif", "swiss_left", "minimal_gallery")
            layout_st = str(item.get("layoutStyle") or default_layouts[idx % len(default_layouts)]).strip().lower()
            full_prompt = _compose_flagship_poster_prompt(
                locked_subject,
                prompt_body,
                title=title,
                subtitle=sub_txt,
                badges=spec_badges or ["匠心结构", "细腻材质", "高级质感"],
                layout_style=layout_st,
                color_palette=str(item.get("colorPalette") or ""),
                typography_tone=str(item.get("typographyTone") or ""),
            )
            clean_photo_prompt = _compose_clean_photo_prompt(
                locked_subject,
                prompt_body,
                color_palette=str(item.get("colorPalette") or ""),
            )
        else:
            # 无字海报底图模式
            full_prompt = _compose_locked_prompt(locked_subject, style_bible, prompt_body, camera=cam)
            clean_photo_prompt = _compose_clean_photo_prompt(locked_subject, prompt_body)
        result.append(
            {
                "seq": idx + 1,
                "role": role,
                "camera": cam,
                "title": title,
                "subtitle": sub_txt,
                "badges": spec_badges,
                "layoutStyle": layout_st,
                "cleanPhotoPrompt": clean_photo_prompt,
                "prompt": full_prompt,
                "targetShotId": base.get("targetShotId", ""),
                "needsProduct": needs_prod,
                "sceneMode": "storyboard" if is_storyboard else "poster",
                "nativeTypography": bool(native_typography and not is_storyboard),
            }
        )
    return {
        "storyTheme": story_theme,
        "styleBible": style_bible,
        "subjectLock": locked_subject,
        "productInsights": product_insights,
        "plannerModel": planner_model or "llm",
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
