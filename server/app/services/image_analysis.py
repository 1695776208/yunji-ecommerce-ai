"""商品图特征提取：全部为确定性计算机视觉计算，不调用任何模型、不编造结论。

设计原则（重要）：
- 这里只输出**可从像素直接算出来**的客观事实：尺寸、主色、亮度、饱和度、背景纯度、透明占比。
- **语义标签**（如「不锈钢保温杯」「双饮式杯盖」）无法从像素确定性推出，必须由多模态模型给出。
  `semantic_tags` 在未接入多模态时一律为空列表并附 `semantic_reason`，
  绝不伪造 —— 上一版前端把保温杯标签硬编码在模板里，换任何图都输出同样五个标签，已废弃。

纯函数，可单测；不依赖网络、不依赖数据库。
"""
from __future__ import annotations

from collections import Counter
from io import BytesIO

import numpy as np
from PIL import Image

# 颜色量化粒度：每通道右移 5 位 → 8 档，共 512 个桶，够区分大类又不会被噪点打散
QUANT_SHIFT = 5


def _quantize(pixels: np.ndarray) -> np.ndarray:
    """RGB → 量化后的整数桶编号。"""
    q = (pixels >> QUANT_SHIFT).astype(np.int32)
    return (q[:, 0] << 6) | (q[:, 1] << 3) | q[:, 2]


def dominant_color(pixels: np.ndarray) -> tuple[tuple[int, int, int], float]:
    """返回 (主色 RGB, 主色占比)。主色取量化桶内像素均值，比取桶中心更接近肉眼观感。"""
    if pixels.size == 0:
        return (0, 0, 0), 0.0
    buckets = _quantize(pixels)
    counts = Counter(buckets.tolist())
    top_bucket, top_count = counts.most_common(1)[0]
    mask = buckets == top_bucket
    mean = pixels[mask].mean(axis=0)
    rgb = tuple(int(round(v)) for v in mean)
    return rgb, round(top_count / len(buckets), 4)


def to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def color_name(rgb: tuple[int, int, int]) -> str:
    """把 RGB 映射成中文色名。按 HSV 分档，确定性规则，无模型。"""
    r, g, b = (v / 255.0 for v in rgb)
    mx, mn = max(r, g, b), min(r, g, b)
    v = mx
    s = 0.0 if mx == 0 else (mx - mn) / mx
    delta = mx - mn

    if v < 0.12:
        return "黑"
    if s < 0.12:
        if v > 0.9:
            return "白"
        return "浅灰" if v > 0.6 else ("中灰" if v > 0.35 else "深灰")

    if mx == r:
        h = 60 * (((g - b) / delta) % 6)
    elif mx == g:
        h = 60 * ((b - r) / delta + 2)
    else:
        h = 60 * ((r - g) / delta + 4)

    if h < 15 or h >= 345:
        name = "红"
    elif h < 40:
        name = "橙"
    elif h < 65:
        name = "黄"
    elif h < 170:
        name = "绿"
    elif h < 195:
        name = "青"
    elif h < 255:
        name = "蓝"
    elif h < 290:
        name = "紫"
    else:
        name = "粉"

    if name == "橙" and v < 0.55:
        return "棕"
    if v > 0.85 and s < 0.35:
        return f"浅{name}"
    if v < 0.35:
        return f"深{name}"
    return name


def _corner_background(pixels: np.ndarray, w: int, h: int) -> tuple[bool, str]:
    """用四角 8×8 小块判断是否纯色背景（商品图常见白底/纯色底）。"""
    k = max(1, min(8, w // 8, h // 8))
    corners = []
    for ys in (slice(0, k), slice(h - k, h)):
        for xs in (slice(0, k), slice(w - k, w)):
            block = pixels.reshape(h, w, 3)[ys, xs].reshape(-1, 3)
            corners.append(block.mean(axis=0))
    corners_arr = np.stack(corners)
    spread = float(np.abs(corners_arr - corners_arr.mean(axis=0)).max())
    mean_rgb = tuple(int(round(v)) for v in corners_arr.mean(axis=0))
    is_flat = spread <= 12.0
    return is_flat, to_hex(mean_rgb) if is_flat else ""


def _subject_bbox(pixels: np.ndarray, w: int, h: int, bg_rgb: tuple[int, int, int]) -> dict | None:
    """以背景色为基准，找出与背景差异显著的像素外接框，估算主体占比与居中程度。"""
    arr = pixels.reshape(h, w, 3).astype(np.int16)
    diff = np.abs(arr - np.array(bg_rgb, dtype=np.int16)).sum(axis=2)
    mask = diff > 60
    if mask.mean() < 0.005 or mask.mean() > 0.98:
        return None
    ys, xs = np.where(mask)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    area_ratio = round(float(mask.mean()), 4)
    center_off = round(
        abs(((x0 + x1) / 2) / w - 0.5) + abs(((y0 + y1) / 2) / h - 0.5), 4
    )
    return {
        "x": x0, "y": y0, "w": x1 - x0 + 1, "h": y1 - y0 + 1,
        "areaRatio": area_ratio,
        "centered": center_off <= 0.08,
        "centerOffset": center_off,
    }


def _layout_hint(w: int, h: int) -> str:
    ratio = round(w / h, 3)
    if abs(ratio - 1) < 0.05:
        return "方图 1:1，适合小红书首图与商品主图"
    if ratio > 1:
        return f"横图 {w}:{h}，适合左图右文排版"
    return f"竖图 {w}:{h}，适合全屏海报与抖音封面"


def analyze(data: bytes) -> dict:
    """输入图片字节，输出客观特征。解码失败抛 ValueError（由调用方转成 4xx）。"""
    try:
        img = Image.open(BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"图片无法解码：{exc}") from exc

    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]

    alpha = arr[:, :, 3]
    transparent_ratio = round(float((alpha < 16).mean()), 4)
    visible_mask = alpha >= 16
    rgb_pixels = arr[:, :, :3].reshape(-1, 3)
    visible = visible_mask.reshape(-1)
    if visible.any():
        rgb_pixels = rgb_pixels[visible]

    dom_rgb, dom_ratio = dominant_color(rgb_pixels)

    # 亮度 / 饱和度只在可见像素上统计：透明区 RGB 是 (0,0,0)，混进去会把亮图误判成暗调
    if visible.any():
        luma_arr = (
            0.299 * rgb_pixels[:, 0] + 0.587 * rgb_pixels[:, 1] + 0.114 * rgb_pixels[:, 2]
        )
        luma = round(float(luma_arr.mean()), 1)
        hsv_visible = np.asarray(
            Image.fromarray(rgb_pixels.reshape(1, -1, 3), "RGB").convert("HSV"),
            dtype=np.float32,
        )
        saturation = round(float(hsv_visible[:, :, 1].mean() / 255.0), 3)
    else:
        luma, saturation = 0.0, 0.0

    # 透明图不该报「纯色背景 #000000」，应明确说透明背景
    if transparent_ratio > 0.5:
        flat_bg, bg_hex, bg_kind = True, "", "透明"
    else:
        flat_bg, bg_hex = _corner_background(arr[:, :, :3], w, h)
        bg_kind = "纯色" if flat_bg else "实景"

    subject = _subject_bbox(arr[:, :, :3], w, h, dom_rgb) if flat_bg and bg_kind != "透明" else None

    tags = [color_name(dom_rgb)]
    facts = {
        "width": w,
        "height": h,
        "ratio": round(w / h, 3),
        "size": f"{w}×{h}",
        "format": (img.format or "").upper(),
        "fileSize": len(data),
        "hasAlpha": has_alpha,
        "transparentRatio": transparent_ratio,
        "dominantColor": {"rgb": list(dom_rgb), "hex": to_hex(dom_rgb), "ratio": dom_ratio},
        "dominantColorName": color_name(dom_rgb),
        "saturation": saturation,
        "brightness": luma,
        "tone": "暗调" if luma < 85 else ("中间调" if luma < 180 else "亮调"),
        "flatBackground": flat_bg,
        "backgroundKind": bg_kind,
        "backgroundColor": bg_hex,
        "subject": subject,
        "layoutHint": _layout_hint(w, h),
    }
    return {
        "facts": facts,
        "tags": tags,
        "summary": _summary(facts),
        "semanticTags": [],
        "semanticReason": "语义标签需多模态模型，由 API 层按实际配置填写",
    }


def _summary(f: dict) -> str:
    """把特征拼成一句人话，全部由上面的实测值组成，无任何猜测。"""
    parts = [
        f"{f['size']}，{f['format'] or '未知格式'}，{f['fileSize'] / 1024:.0f}KB",
        f"主色 {f['dominantColorName']} {f['dominantColor']['hex']}（占 {f['dominantColor']['ratio'] * 100:.0f}%）",
        f"平均亮度 {f['brightness']}（{f['tone']}），饱和度 {f['saturation']:.2f}",
    ]
    if f["backgroundKind"] == "纯色":
        parts.append(f"纯色背景 {f['backgroundColor']}")
    elif f["backgroundKind"] == "透明":
        parts.append(f"透明背景（透明像素 {f['transparentRatio'] * 100:.1f}%）")
    else:
        parts.append("背景非纯色（实景图）")
    if f["subject"]:
        s = f["subject"]
        parts.append(
            f"主体占比 {s['areaRatio'] * 100:.0f}%，{'居中' if s['centered'] else '偏心'}"
        )
    parts.append(f["layoutHint"])
    return "；".join(parts)
