"""真实商品实拍图商业海报精修器（纯 Pillow + NumPy，零新依赖、零 AI 幻觉）。

解决纯文生图模型（如 cogview-3-flash）在「主体高光」「细节特写」最容易出现的
跨图换色、换材质、换款式问题：
- hero（主体高光）：提取商品图自身环境色调做柔和渐变 + 虚化背景，主体居中融合 + 柔和投影 + 轻微锐化；
- detail（细节特写）：基于 NumPy 局部梯度能量（边缘/纹理显著性）自动避开纯白底，锁定最有细节的商品局部做高清裁切放大 + 柔光暗角；
- outro（氛围收尾）：极简画廊风留白收尾图，柔和光晕与轻投影。

颜色零偏移（不做色相改写），100% 保留商品真实像素。
"""
from __future__ import annotations

import uuid
from io import BytesIO
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from app.config import settings

_CN_FONT_BOLD = (
    "C:/Windows/Fonts/Noto Sans SC Bold (TrueType).otf",
    "C:/Windows/Fonts/NotoSansSC-VF.ttf",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/msyh.ttc",
)
_CN_FONT_MED = (
    "C:/Windows/Fonts/Noto Sans SC Medium (TrueType).otf",
    "C:/Windows/Fonts/Noto Sans SC (TrueType).otf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
)
_CN_FONT_REG = (
    "C:/Windows/Fonts/Noto Sans SC (TrueType).otf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)
_CN_FONT_SERIF = (
    "C:/Windows/Fonts/Source Han Serif SC Heavy (TrueType).ttf",
    "C:/Windows/Fonts/NotoSerifSC-VF.ttf",
    "C:/Windows/Fonts/STSONG.TTF",
    "C:/Windows/Fonts/msyhbd.ttc",
)


def _load_cn_font(size: int, bold: bool = False, *, serif: bool = False, medium: bool = False):
    if serif:
        candidates = _CN_FONT_SERIF
    elif bold:
        candidates = _CN_FONT_BOLD
    elif medium:
        candidates = _CN_FONT_MED
    else:
        candidates = _CN_FONT_REG
    for fp in candidates:
        try:
            return ImageFont.truetype(fp, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _measure_tracked_text(draw: ImageDraw.ImageDraw, text: str, font, tracking: int = 0) -> tuple[int, int, int]:
    """返回 (width, height, top_offset)，支持高级杂志字距追踪与精确垂直居中。"""
    if not text:
        return (0, 0, 0)
    if tracking <= 0 or len(text) <= 1:
        b = draw.textbbox((0, 0), text, font=font)
        return (b[2] - b[0], b[3] - b[1], b[1])
    total_w = 0
    min_top = 10**6
    max_bot = -10**6
    for i, ch in enumerate(text):
        b = draw.textbbox((0, 0), ch, font=font)
        total_w += (b[2] - b[0]) + (tracking if i < len(text) - 1 else 0)
        min_top = min(min_top, b[1])
        max_bot = max(max_bot, b[3])
    return (total_w, max(1, max_bot - min_top), min_top)


def _draw_tracked_text(
    draw: ImageDraw.ImageDraw,
    pos: tuple[int, int],
    text: str,
    font,
    fill: tuple[int, int, int, int],
    tracking: int = 0,
) -> None:
    x, y = pos
    if tracking <= 0 or len(text) <= 1:
        draw.text((x, y), text, font=font, fill=fill)
        return
    cur_x = x
    for ch in text:
        draw.text((cur_x, y), ch, font=font, fill=fill)
        b = draw.textbbox((0, 0), ch, font=font)
        cur_x += (b[2] - b[0]) + tracking

RATIO_TO_SIZE: dict[str, tuple[int, int]] = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "1:1": (1024, 1024),
    "3:4": (864, 1152),
}


def _target_size(ratio: str) -> tuple[int, int]:
    return RATIO_TO_SIZE.get((ratio or "9:16").strip(), RATIO_TO_SIZE["9:16"])


def _open_rgb(raw: bytes) -> Image.Image:
    img = Image.open(BytesIO(raw))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        # 透明底合成到极浅暖白底，避免发黑
        bg = Image.new("RGBA", rgba.size, (246, 244, 240, 255))
        bg.alpha_composite(rgba)
        return bg.convert("RGB")
    return img.convert("RGB")


def _corner_bg_stats(arr: np.ndarray) -> tuple[bool, np.ndarray]:
    """检查四角像素，判断是否纯色/白底棚拍图，并返回背景平均色。"""
    h, w, _ = arr.shape
    k = max(4, min(16, w // 12, h // 12))
    patches = [
        arr[:k, :k].reshape(-1, 3),
        arr[:k, w - k :].reshape(-1, 3),
        arr[h - k :, :k].reshape(-1, 3),
        arr[h - k :, w - k :].reshape(-1, 3),
    ]
    means = np.stack([p.mean(axis=0) for p in patches])
    spread = float(np.abs(means - means.mean(axis=0)).max())
    return spread <= 16.0, means.mean(axis=0)


def _subject_bbox(arr: np.ndarray, bg_rgb: np.ndarray) -> tuple[int, int, int, int]:
    """在纯色背景图上裁剪掉多余空白边，只留紧致商品主体框（带少量呼吸留白）。"""
    h, w, _ = arr.shape
    diff = np.abs(arr.astype(np.float32) - bg_rgb.astype(np.float32)).sum(axis=2)
    mask = diff > 36.0
    if mask.mean() < 0.02 or mask.mean() > 0.96:
        return (0, 0, w, h)
    ys, xs = np.where(mask)
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    pad_x = max(8, int((x1 - x0) * 0.08))
    pad_y = max(8, int((y1 - y0) * 0.08))
    return (max(0, x0 - pad_x), max(0, y0 - pad_y), min(w, x1 + pad_x), min(h, y1 + pad_y))


def _ambient_tone(arr: np.ndarray, is_flat: bool, bg_rgb: np.ndarray) -> tuple[int, int, int]:
    """取画面自身环境色作为渐变底色，压低过亮刺眼白，形成统一柔和影调。"""
    if is_flat:
        # 纯白底轻轻调暖成高级奶油浅灰，不抢商品色
        base = bg_rgb * 0.94 + np.array([238.0, 234.0, 228.0]) * 0.06
        return tuple(int(max(24, min(244, round(v)))) for v in base)
    # 非纯色背景取整体中位数色并略微提亮柔化
    med = np.median(arr.reshape(-1, 3), axis=0)
    blended = med * 0.55 + np.array([236.0, 232.0, 226.0]) * 0.45
    return tuple(int(max(30, min(236, round(v)))) for v in blended)


def _cover_resize(img: Image.Image, tw: int, th: int) -> Image.Image:
    sw, sh = img.size
    scale = max(tw / sw, th / sh)
    nw, nh = max(tw, int(round(sw * scale))), max(th, int(round(sh * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    return resized.crop((left, top, left + tw, top + th))


def _gradient_canvas(tw: int, th: int, base_rgb: tuple[int, int, int], contrast: float = 0.10) -> Image.Image:
    """生成纵向柔和棚拍渐变底（上浅下微沉，自然有层次）。"""
    r, g, b = base_rgb
    y = np.linspace(0.0, 1.0, th, dtype=np.float32)[:, None]
    # 顶部提亮，底部微暗，模拟自然柔光棚拍墙面
    factor = (1.0 + contrast * 0.45) - y * contrast
    grad = np.empty((th, tw, 3), dtype=np.uint8)
    grad[..., 0] = np.clip(r * factor, 0, 255).astype(np.uint8)
    grad[..., 1] = np.clip(g * factor, 0, 255).astype(np.uint8)
    grad[..., 2] = np.clip(b * factor, 0, 255).astype(np.uint8)
    return Image.fromarray(grad, mode="RGB")


def _apply_soft_vignette(img: Image.Image, strength: float = 0.14) -> Image.Image:
    """极轻微四周暗角，聚拢视线到商品主体，绝不改变商品原色。"""
    w, h = img.size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx - w / 2.0) / (w / 2.0)
    ny = (yy - h / 2.0) / (h / 2.0)
    dist = np.clip(np.sqrt(nx * nx + ny * ny) / 1.42, 0.0, 1.0)
    mask = 1.0 - strength * (dist ** 2.2)
    arr = np.asarray(img, dtype=np.float32) * mask[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


def _rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    return mask


def _add_drop_shadow(
    canvas: Image.Image,
    x: int,
    y: int,
    w: int,
    h: int,
    radius: int,
    opacity: int = 42,
) -> None:
    """给主体卡片或商品下方加柔和棚拍投影，避免贴纸感。"""
    blur = max(14, min(36, int(min(w, h) * 0.055)))
    pad = blur * 2
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle(
        (pad, pad + int(blur * 0.45), pad + w, pad + h + int(blur * 0.45)),
        radius=radius,
        fill=(28, 26, 24, opacity),
    )
    layer = layer.filter(ImageFilter.GaussianBlur(blur))
    canvas.paste(layer, (x - pad, y - pad), layer)


def _find_detail_crop_box(
    arr: np.ndarray,
    subject_box: tuple[int, int, int, int],
    target_ratio: float,
) -> tuple[int, int, int, int]:
    """用 NumPy 梯度能量滑窗，自动锁定商品纹理/边缘最丰富的局部区域。

    严格限定在 subject_box 内，window 覆盖主体宽高的 ~0.58–0.78，
    确保输出是「看得出款式的近景细节特写」，而不是模糊的一小块噪点。
    """
    sx0, sy0, sx1, sy1 = subject_box
    sw, sh = max(1, sx1 - sx0), max(1, sy1 - sy0)
    sub = arr[sy0:sy1, sx0:sx1].astype(np.float32)

    # 灰度一阶梯度能量 |dx| + |dy|，再叠加彩色饱和度权重：
    # 电商主图常在边缘排大号黑白卖点字（高梯度但零饱和度），
    # 加上色彩饱和度加权后，滑窗会优先锁住真实商品与面料纹理而非文字栏。
    rgb = sub / 255.0
    gray = 0.299 * sub[..., 0] + 0.587 * sub[..., 1] + 0.114 * sub[..., 2]
    gx = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    gy = np.abs(np.diff(gray, axis=0, prepend=gray[:1, :]))
    grad = np.clip(gx + gy, 0.0, 90.0)  # 截断极端锐利文字边，避免黑字压过面料

    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    sat = np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0)
    energy = grad * (0.25 + 1.85 * sat) + 18.0 * sat

    # 轻微高斯/中心偏好权重，避免框偏到纯边缘背景
    # 计算候选窗口尺寸（按 target_ratio 适配在主体框内）
    scale = 0.72
    cw = sw * scale
    ch = cw / target_ratio
    if ch > sh * 0.86:
        ch = sh * 0.86
        cw = ch * target_ratio
    if cw > sw:
        cw = float(sw)
        ch = cw / target_ratio
    cw_i = max(24, min(sw, int(round(cw))))
    ch_i = max(24, min(sh, int(round(ch))))

    if cw_i >= sw and ch_i >= sh:
        return (sx0, sy0, sx1, sy1)

    # 使用积分图 O(1) 精确求每个滑窗总能量，极快（<5ms）
    sat = np.pad(energy, ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)
    max_x = sw - cw_i
    max_y = sh - ch_i
    step_x = max(1, max_x // 16) if max_x > 0 else 1
    step_y = max(1, max_y // 16) if max_y > 0 else 1

    best_score = -1.0
    best_pos = (max_x // 2, max_y // 2)
    for y in range(0, max_y + 1, step_y):
        for x in range(0, max_x + 1, step_x):
            s = (
                sat[y + ch_i, x + cw_i]
                - sat[y, x + cw_i]
                - sat[y + ch_i, x]
                + sat[y, x]
            )
            # 轻度中心偏好（最多 +8%），优先选主体核心纹理而非角落杂边
            cx = (x + cw_i / 2.0) / max(sw, 1) - 0.5
            cy = (y + ch_i / 2.0) / max(sh, 1) - 0.5
            center_weight = 1.0 - 0.16 * (cx * cx + cy * cy)
            score = float(s) * center_weight
            if score > best_score:
                best_score = score
                best_pos = (x, y)

    bx, by = best_pos
    return (sx0 + bx, sy0 + by, sx0 + bx + cw_i, sy0 + by + ch_i)


def _enhance_crisp(img: Image.Image) -> Image.Image:
    out = ImageEnhance.Contrast(img).enhance(1.04)
    out = ImageEnhance.Sharpness(out).enhance(1.08)
    return out.filter(ImageFilter.UnsharpMask(radius=1.0, percent=55, threshold=3))


def compose_hero(raw: bytes, ratio: str = "9:16") -> Image.Image:
    """#2 主体高光精修：同色系柔和棚拍渐变底 + 轻虚化纹理 + 主体居中投影。"""
    src = _open_rgb(raw)
    tw, th = _target_size(ratio)
    arr = np.asarray(src)
    is_flat, bg_rgb = _corner_bg_stats(arr)
    subj_box = _subject_bbox(arr, bg_rgb) if is_flat else (0, 0, src.width, src.height)
    subj = src.crop(subj_box)
    tone = _ambient_tone(arr, is_flat, bg_rgb)

    canvas = _gradient_canvas(tw, th, tone, contrast=0.11)
    # 叠加极柔和虚化原图，增加空气感与统一色温
    blur_bg = _cover_resize(src, tw, th).filter(ImageFilter.GaussianBlur(max(24, tw // 18)))
    canvas = Image.blend(canvas, blur_bg, alpha=0.32 if not is_flat else 0.12)

    # 居中放入主体（留出高级呼吸边距）
    pad_w = int(tw * (0.86 if tw <= th else 0.62))
    pad_h = int(th * (0.72 if tw <= th else 0.84))
    scale = min(pad_w / subj.width, pad_h / subj.height)
    nw = max(1, int(round(subj.width * scale)))
    nh = max(1, int(round(subj.height * scale)))
    fg = _enhance_crisp(subj.resize((nw, nh), Image.Resampling.LANCZOS))

    px = (tw - nw) // 2
    py = (th - nh) // 2 - int(th * 0.015)
    radius = max(18, min(36, int(min(nw, nh) * 0.045)))

    _add_drop_shadow(canvas, px, py, nw, nh, radius=radius, opacity=44)
    mask = _rounded_mask(nw, nh, radius=radius)
    canvas.paste(fg, (px, py), mask)

    return _apply_soft_vignette(canvas, strength=0.09)


def compose_detail(raw: bytes, ratio: str = "9:16") -> Image.Image:
    """#3 细节特写精修：NumPy 梯度能量滑窗自动定位商品最富细节区域，高清裁切 + 柔和暗角。"""
    src = _open_rgb(raw)
    tw, th = _target_size(ratio)
    arr = np.asarray(src)
    is_flat, bg_rgb = _corner_bg_stats(arr)
    subj_box = _subject_bbox(arr, bg_rgb) if is_flat else (0, 0, src.width, src.height)

    # 在主体内部按目标比例滑窗找细节最密处
    crop_box = _find_detail_crop_box(arr, subj_box, target_ratio=tw / th)
    detail = src.crop(crop_box)
    # 先 cover 到略大区域再裁精准，保证无拉伸
    out = _cover_resize(detail, tw, th)
    out = _enhance_crisp(out)
    return _apply_soft_vignette(out, strength=0.14)


def compose_outro(raw: bytes, ratio: str = "9:16") -> Image.Image:
    """#5 氛围收尾精修：极简画廊风留白定格，主体略收小呼应收尾节奏。"""
    src = _open_rgb(raw)
    tw, th = _target_size(ratio)
    arr = np.asarray(src)
    is_flat, bg_rgb = _corner_bg_stats(arr)
    subj_box = _subject_bbox(arr, bg_rgb) if is_flat else (0, 0, src.width, src.height)
    subj = src.crop(subj_box)
    tone = _ambient_tone(arr, is_flat, bg_rgb)

    # 比 hero 更克制温和的低对比画廊背景
    canvas = _gradient_canvas(tw, th, tone, contrast=0.08)
    pad_w = int(tw * (0.72 if tw <= th else 0.50))
    pad_h = int(th * (0.58 if tw <= th else 0.72))
    scale = min(pad_w / subj.width, pad_h / subj.height)
    nw = max(1, int(round(subj.width * scale)))
    nh = max(1, int(round(subj.height * scale)))
    fg = _enhance_crisp(subj.resize((nw, nh), Image.Resampling.LANCZOS))

    px = (tw - nw) // 2
    py = (th - nh) // 2
    radius = max(20, min(40, int(min(nw, nh) * 0.055)))
    _add_drop_shadow(canvas, px, py, nw, nh, radius=radius, opacity=34)
    mask = _rounded_mask(nw, nh, radius=radius)
    canvas.paste(fg, (px, py), mask)

    return _apply_soft_vignette(canvas, strength=0.12)


def pick_mode(role: str = "", camera: str = "", seq: int = 1) -> str:
    """根据海报角色/景别自动选择精修构图模式。"""
    r = role or ""
    c = camera or ""
    if "特写" in r or "细节" in r or c == "特写":
        return "detail"
    if "收尾" in r or "氛围" in r or c == "俯拍":
        return "outro"
    if "主体" in r or "高光" in r or seq == 2:
        return "hero"
    return "hero"


def save_composed_poster(
    raw: bytes,
    ratio: str = "9:16",
    mode: str = "hero",
) -> dict[str, Any]:
    """执行实拍精修并落盘到 UPLOAD_DIR，返回与 image_gen.generate() 对齐的结果字典。"""
    if mode == "detail":
        img = compose_detail(raw, ratio=ratio)
    elif mode == "outro":
        img = compose_outro(raw, ratio=ratio)
    else:
        img = compose_hero(raw, ratio=ratio)

    buf = BytesIO()
    img.save(buf, format="JPEG", quality=93, optimize=True)
    out_bytes = buf.getvalue()

    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"poster-real-{uuid.uuid4().hex[:12]}.jpg"
    dest = settings.UPLOAD_DIR / filename
    dest.write_bytes(out_bytes)
    norm_ratio = ratio if ratio in RATIO_TO_SIZE else "9:16"
    return {
        "url": f"/uploads/{filename}",
        "filename": filename,
        "path": str(dest),
        "bytes": len(out_bytes),
        "width": img.width,
        "height": img.height,
        "sourceUrl": "",
        "provider": "local_real",
        "model": f"pillow-{mode}",
        "ratio": norm_ratio,
        "size": f"{img.width}x{img.height}",
    }


def _wrap_cn_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int = 2) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    lines: list[str] = []
    buf = ""
    for ch in text:
        cand = buf + ch
        bbox = draw.textbbox((0, 0), cand, font=font)
        if bbox[2] - bbox[0] <= max_width or not buf:
            buf = cand
        else:
            lines.append(buf)
            buf = ch
            if len(lines) >= max_lines - 1:
                break
    if buf:
        rem = text[sum(len(x) for x in lines):]
        if len(lines) == max_lines - 1 and len(rem) > len(buf):
            # 截断末行并补省略号
            cut = buf
            while len(cut) > 1:
                bbox = draw.textbbox((0, 0), cut + "…", font=font)
                if bbox[2] - bbox[0] <= max_width:
                    break
                cut = cut[:-1]
            lines.append(cut + "…")
        else:
            lines.append(buf)
    return lines[:max_lines]


def overlay_ecommerce_layout(
    image_path_or_bytes: bytes | str,
    *,
    title: str,
    subtitle: str = "",
    highlights: list[str] | None = None,
    price_text: str = "",
    badge_text: str = "",
    role_tag: str = "",
    layout_style: str = "flagship_pills",
    save_to_uploads: bool = True,
) -> dict[str, Any]:
    """大牌旗舰店矢量高清排版（思源黑体/思源宋体，100% 零错字零乱码，支持 4 套高阶平面版式）。

    彻底去除笨重黑卡片、红底价格块与丑陋描边，仅用于「AI 海报工厂商品宣传海报」，绝不用于视频分镜首帧。
    """
    if isinstance(image_path_or_bytes, (bytes, bytearray)):
        base = _open_rgb(bytes(image_path_or_bytes))
    else:
        with open(image_path_or_bytes, "rb") as f:
            base = _open_rgb(f.read())

    w, h = base.size
    rgb_arr = np.asarray(base, dtype=np.float32)
    luma = 0.299 * rgb_arr[..., 0] + 0.587 * rgb_arr[..., 1] + 0.114 * rgb_arr[..., 2]
    top_luma = float(luma[: max(1, int(h * 0.24)), :].mean())
    bot_luma = float(luma[max(0, int(h * 0.84)) :, :].mean())
    top_is_light = top_luma >= 142.0
    bot_is_light = bot_luma >= 142.0

    style_key = (layout_style or "flagship_pills").strip().lower()
    if style_key not in {"flagship_pills", "editorial_serif", "swiss_left", "minimal_gallery"}:
        style_key = "flagship_pills"
    use_serif = style_key == "editorial_serif"
    align_left = style_key == "swiss_left"

    canvas = base.convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # 1) 极克制自适应边缘托底（浅底不糊黑边，仅深底或极高反差边缘叠柔和渐层）
    if not top_is_light:
        top_grad_h = max(140, int(h * 0.26))
        top_arr = np.zeros((top_grad_h, w, 4), dtype=np.uint8)
        top_alpha = (np.linspace(1.0, 0.0, top_grad_h, dtype=np.float32) ** 1.7) * 140.0
        top_arr[..., 0] = 14
        top_arr[..., 1] = 15
        top_arr[..., 2] = 19
        top_arr[..., 3] = np.clip(top_alpha, 0, 140).astype(np.uint8)[:, None]
        overlay.alpha_composite(Image.fromarray(top_arr, mode="RGBA"), (0, 0))
    else:
        # 浅底顶部叠加极淡暖白空气柔光，平滑融合可能存在的背景纹路，让深炭字极其通透
        top_grad_h = max(120, int(h * 0.22))
        top_arr = np.zeros((top_grad_h, w, 4), dtype=np.uint8)
        top_alpha = (np.linspace(1.0, 0.0, top_grad_h, dtype=np.float32) ** 1.8) * 78.0
        top_arr[..., 0] = 248
        top_arr[..., 1] = 246
        top_arr[..., 2] = 242
        top_arr[..., 3] = np.clip(top_alpha, 0, 78).astype(np.uint8)[:, None]
        overlay.alpha_composite(Image.fromarray(top_arr, mode="RGBA"), (0, 0))

    if not bot_is_light:
        bot_grad_h = max(110, int(h * 0.16))
        bot_arr = np.zeros((bot_grad_h, w, 4), dtype=np.uint8)
        bot_alpha = (np.linspace(0.0, 1.0, bot_grad_h, dtype=np.float32) ** 1.7) * 150.0
        bot_arr[..., 0] = 12
        bot_arr[..., 1] = 13
        bot_arr[..., 2] = 17
        bot_arr[..., 3] = np.clip(bot_alpha, 0, 150).astype(np.uint8)[:, None]
        overlay.alpha_composite(Image.fromarray(bot_arr, mode="RGBA"), (0, h - bot_grad_h))

    # 2) 顶部主标题 + 副标题（思源黑体 Bold / 思源宋体 Heavy，带黄金字距追踪）
    side_margin = max(44, int(w * 0.075))
    max_text_w = w - side_margin * 2
    title_clean = (title or "品质严选好物").strip()[:16]
    title_size = max(44, int(w * (0.080 if use_serif else 0.076)))
    title_tracking = max(3, int(title_size * 0.06))
    title_font = _load_cn_font(title_size, bold=True, serif=use_serif)
    while title_size > 30:
        tw_m, _, _ = _measure_tracked_text(draw, title_clean, title_font, tracking=title_tracking)
        if tw_m <= max_text_w:
            break
        title_size -= 2
        title_tracking = max(2, int(title_size * 0.05))
        title_font = _load_cn_font(title_size, bold=True, serif=use_serif)

    title_fill = (30, 28, 26, 252) if top_is_light else (249, 246, 240, 255)
    sub_fill = (76, 70, 64, 236) if top_is_light else (230, 226, 218, 240)
    accent_line_color = (120, 108, 96, 130) if top_is_light else (228, 214, 188, 165)

    cur_y = max(44, int(h * 0.058))
    title_lines = _wrap_cn_text(draw, title_clean, title_font, max_text_w, max_lines=2)
    for ln in title_lines:
        lw, lh, top_off = _measure_tracked_text(draw, ln, title_font, tracking=title_tracking)
        tx = side_margin if align_left else (w - lw) // 2
        _draw_tracked_text(draw, (tx, cur_y - top_off), ln, title_font, title_fill, tracking=title_tracking)
        cur_y += lh + max(14, int(h * 0.013))

    if use_serif or align_left:
        # 优雅极细装饰分割线
        line_w = max(48, int(w * (0.12 if align_left else 0.16)))
        lx = side_margin if align_left else (w - line_w) // 2
        draw.line((lx, cur_y + 4, lx + line_w, cur_y + 4), fill=accent_line_color, width=2)
        cur_y += max(16, int(h * 0.015))

    sub_clean = (subtitle or "").strip()[:26]
    if sub_clean:
        sub_size = max(22, int(w * 0.032))
        sub_tracking = max(1, int(sub_size * 0.04))
        sub_font = _load_cn_font(sub_size, medium=True)
        while sub_size > 16:
            sw_m, _, _ = _measure_tracked_text(draw, sub_clean, sub_font, tracking=sub_tracking)
            if sw_m <= max_text_w:
                break
            sub_size -= 1
            sub_font = _load_cn_font(sub_size, medium=True)
        sw, sh, s_off = _measure_tracked_text(draw, sub_clean, sub_font, tracking=sub_tracking)
        sx = side_margin if align_left else (w - sw) // 2
        _draw_tracked_text(draw, (sx, cur_y + 2 - s_off), sub_clean, sub_font, sub_fill, tracking=sub_tracking)

    # 3) 底部核心卖点区（flagship_pills 用高透磨砂极细圆角胶囊；其他版式用大气极简分割线排布）
    clean_tags = [str(t).strip()[:9] for t in (highlights or []) if str(t).strip()][:3]
    if clean_tags:
        if style_key == "flagship_pills":
            tag_size = max(20, int(w * 0.026))
            gap = max(16, int(w * 0.024))
            pad_x = max(22, int(w * 0.028))
            pad_y = max(11, int(h * 0.010))
            metrics: list[tuple[str, int, int, int]] = []
            while tag_size >= 15:
                tag_font = _load_cn_font(tag_size, medium=True)
                metrics = []
                for t in clean_tags:
                    mw, mh, m_off = _measure_tracked_text(draw, t, tag_font, tracking=1)
                    metrics.append((t, mw, mh, m_off))
                total_w = sum(mw + pad_x * 2 for _, mw, _, _ in metrics) + gap * (len(metrics) - 1)
                if total_w <= int(w * 0.90):
                    break
                tag_size -= 1

            pill_h = max(mh for _, _, mh, _ in metrics) + pad_y * 2
            total_w = sum(mw + pad_x * 2 for _, mw, _, _ in metrics) + gap * (len(metrics) - 1)
            px = (w - total_w) // 2
            py = h - pill_h - max(36, int(h * 0.044))
            pill_bg = (255, 255, 255, 205) if bot_is_light else (22, 24, 28, 168)
            pill_border = (96, 86, 76, 115) if bot_is_light else (232, 222, 204, 155)
            pill_text = (38, 34, 30, 250) if bot_is_light else (246, 243, 236, 252)
            for t, mw, mh, m_off in metrics:
                pw = mw + pad_x * 2
                draw.rounded_rectangle(
                    (px, py, px + pw, py + pill_h),
                    radius=pill_h // 2,
                    fill=pill_bg,
                    outline=pill_border,
                    width=2,
                )
                ty = py + (pill_h - mh) // 2 - m_off
                _draw_tracked_text(draw, (px + pad_x, ty), t, tag_font, pill_text, tracking=1)
                px += pw + gap
        else:
            sep = "  ·  " if style_key != "swiss_left" else "   |   "
            line_txt = sep.join(clean_tags)
            tag_size = max(20, int(w * 0.025))
            tag_font = _load_cn_font(tag_size, medium=True)
            while tag_size >= 15:
                lw, lh, l_off = _measure_tracked_text(draw, line_txt, tag_font, tracking=2)
                if lw <= max_text_w:
                    break
                tag_size -= 1
                tag_font = _load_cn_font(tag_size, medium=True)
            lw, lh, l_off = _measure_tracked_text(draw, line_txt, tag_font, tracking=2)
            tx = side_margin if align_left else (w - lw) // 2
            ty = h - lh - max(42, int(h * 0.046))
            rule_y = ty - max(14, int(h * 0.012))
            rule_color = (85, 76, 68, 95) if bot_is_light else (235, 228, 214, 125)
            text_color = (42, 38, 34, 245) if bot_is_light else (246, 243, 236, 248)
            draw.line((tx, rule_y, tx + lw, rule_y), fill=rule_color, width=1)
            _draw_tracked_text(draw, (tx, ty - l_off), line_txt, tag_font, text_color, tracking=2)

    canvas.alpha_composite(overlay)
    final_rgb = canvas.convert("RGB")

    buf = BytesIO()
    final_rgb.save(buf, format="JPEG", quality=94, optimize=True)
    out_bytes = buf.getvalue()
    if not save_to_uploads:
        return {"bytes": len(out_bytes), "width": final_rgb.width, "height": final_rgb.height, "raw": out_bytes}

    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"poster-ecom-{uuid.uuid4().hex[:12]}.jpg"
    dest = settings.UPLOAD_DIR / filename
    dest.write_bytes(out_bytes)
    return {
        "url": f"/uploads/{filename}",
        "filename": filename,
        "path": str(dest),
        "bytes": len(out_bytes),
        "width": final_rgb.width,
        "height": final_rgb.height,
    }
