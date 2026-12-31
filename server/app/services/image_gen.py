"""多引擎海报生图适配器：默认智谱 CogView-3-Flash（免费直连）+ Google Nano Banana（可选）。

支持两种引擎（provider）：
1. zhipu（默认，免费）：智谱 CogView-3-Flash（/images/generations）
   - 复用 VISION_API_KEY / VIDEO_API_KEY，无需额外充值
   - 原生支持 9:16 (768x1344) / 16:9 (1344x768) / 1:1 (1024x1024) / 3:4 (864x1152)
   - 生成后自动下载落盘到 server/data/uploads/，避免远程临时链接过期
2. google（可选，需绑定结算）：Google Gemini Interactions API（gemini-nano-banana-2.1）
   - 支持带商品参考图生图；未绑定结算的 Free Tier 会返回 429 limit:0，
     本模块会返回明确提示引导切回智谱免费生图。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import subprocess
import tempfile
import threading
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from app.config import settings

logger = logging.getLogger(__name__)

_GFLOW_IMAGE_LOCK = threading.Lock()
VALID_PROVIDERS = ("google_flow", "modelscope", "dashscope", "siliconflow", "zhipu", "google")
VALID_RATIOS = ("9:16", "16:9", "1:1", "3:4")
MIN_VALID_IMAGE_BYTES = 2048
MAX_PROMPT_CHARS_ZHIPU = 900
MAX_PROMPT_CHARS_MODELSCOPE = 1200
MAX_PROMPT_CHARS_DASHSCOPE = 1200
MAX_PROMPT_CHARS_SILICONFLOW = 1500
MAX_PROMPT_CHARS_GOOGLE = 2000

DEFAULT_NEGATIVE_PROMPT = "文字, 字幕, 标题, 标语, 水印, 价格标签, logo, 边框, 拼图, 模糊, 畸变, 塑料感, 低画质"
POSTER_NEGATIVE_PROMPT = "原图旧促销文字, 旧横幅, 旧底栏, 水印, 错别字, 乱码, 残缺字, 文字描边, 文字外发光, 立体浮雕艺术字, 拼图, 模糊, 畸变, 塑料感, 低画质"


def _is_native_poster_prompt(prompt: str) -> bool:
    p = prompt or ""
    return any(
        k in p
        for k in (
            "minimalist Chinese typography",
            "精准中文排版",
            "彻底去除参考图原有的所有促销文字",
            "大号粗体主标题",
            "卖点胶囊",
            "Remove all original promotional",
        )
    )

RATIO_TO_ZHIPU_SIZE: dict[str, str] = {
    "9:16": "768x1344",
    "16:9": "1344x768",
    "1:1": "1024x1024",
    "3:4": "864x1152",
}

RATIO_TO_DASHSCOPE_SIZE: dict[str, str] = {
    "9:16": "928*1664",
    "16:9": "1664*928",
    "1:1": "1328*1328",
    "3:4": "1140*1472",
}

RATIO_TO_SILICONFLOW_SIZE: dict[str, str] = {
    "9:16": "928x1664",
    "16:9": "1664x928",
    "1:1": "1024x1024",
    "3:4": "1140x1472",
}


class ImageNotConfigured(RuntimeError):
    """未配置生图模型或密钥。"""


class ImageGenError(RuntimeError):
    """生图调用、解码或落盘失败。"""


def _make_client(timeout: float | None = None, follow_redirects: bool = True) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {
        "timeout": timeout or max(settings.IMAGE_TIMEOUT, 60.0),
        "follow_redirects": follow_redirects,
    }
    proxy = (settings.VIDEO_PROXY or "").strip()
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.AsyncClient(**kwargs)


def _infer_provider_from_model(model: str | None) -> str | None:
    m = (model or "").strip().lower()
    if not m:
        return None
    if m in {"nano3", "nano2", "nano2-lite", "nano-3", "nano-2.1"} or m.startswith("google-flow/"):
        return "google_flow"
    if m.startswith("qwen-image") or m.startswith("wan"):
        return "dashscope"
    if m.startswith("cogview"):
        return "zhipu"
    if "qwen/qwen-image" in m or "kolors" in m or m.startswith("black-forest-labs/"):
        return "siliconflow"
    if m.startswith("gemini-") or "banana" in m:
        return "google"
    return None


def resolve_provider(provider: str | None = None, model: str | None = None) -> str:
    p = (provider or "").strip().lower()
    if p in VALID_PROVIDERS:
        return p
    inferred = _infer_provider_from_model(model)
    if inferred:
        return inferred
    return settings.active_image_provider


def default_model(provider: str) -> str:
    if provider == "google_flow":
        return settings.GFLOW_IMAGE_MODEL or "nano3"
    if provider == "modelscope":
        return settings.MODELSCOPE_IMAGE_MODEL or "Qwen/Qwen-Image-Edit"
    if provider == "dashscope":
        return settings.DASHSCOPE_IMAGE_MODEL or "qwen-image-2.0"
    if provider == "google":
        return settings.GEMINI_IMAGE_MODEL or "gemini-nano-banana-2.1"
    if provider == "siliconflow":
        return settings.SILICONFLOW_IMAGE_MODEL or "Qwen/Qwen-Image-Edit"
    return settings.IMAGE_MODEL or "cogview-3-flash"


def is_provider_configured(provider: str) -> bool:
    if provider == "google_flow":
        return settings.gflow_configured
    if provider == "modelscope":
        return settings.modelscope_image_configured
    if provider == "dashscope":
        return settings.dashscope_image_configured
    if provider == "siliconflow":
        return settings.siliconflow_image_configured
    if provider == "google":
        return settings.google_image_configured
    if provider == "zhipu":
        return settings.zhipu_image_configured
    return False


def is_configured(provider: str | None = None) -> bool:
    if provider and provider.strip().lower() in VALID_PROVIDERS:
        return is_provider_configured(provider.strip().lower())
    return settings.image_configured


def reason_unavailable(provider: str | None = None) -> str:
    p = resolve_provider(provider)
    if p == "google_flow":
        return "未检测到本机 gflow CLI：请先安装 gflow-cli 并完成 Google Flow 登录"
    if p == "modelscope":
        if not settings.MODELSCOPE_API_KEY:
            return "未配置魔搭社区令牌：请在 server/.env 填写 MODELSCOPE_API_KEY"
        return "未配置魔搭生图模型：请在 server/.env 填写 MODELSCOPE_IMAGE_MODEL=Qwen/Qwen-Image-Edit"
    if p == "dashscope":
        if not settings.DASHSCOPE_API_KEY:
            return "未配置阿里云千问密钥：请在 server/.env 填写 DASHSCOPE_API_KEY"
        return "未配置阿里云千问生图模型：请在 server/.env 填写 DASHSCOPE_IMAGE_MODEL=qwen-image-2.0"
    if p == "siliconflow":
        if not settings.siliconflow_image_api_key:
            return "未配置硅基流动密钥：请在 server/.env 填写 SILICONFLOW_IMAGE_API_KEY 或 EMBEDDING_API_KEY"
        return "未配置硅基流动生图模型：请在 server/.env 填写 SILICONFLOW_IMAGE_MODEL=Qwen/Qwen-Image-Edit"
    if p == "google":
        if not settings.gemini_api_key:
            return "未配置 Google Gemini 密钥（GEMINI_API_KEY）"
        return "未配置 Google 生图模型（GEMINI_IMAGE_MODEL）"
    if not settings.zhipu_image_api_key:
        return "未配置智谱密钥：请在 server/.env 填写 IMAGE_API_KEY 或 VISION_API_KEY"
    if not settings.IMAGE_MODEL:
        return "未配置智谱生图模型：请在 server/.env 填写 IMAGE_MODEL=cogview-3-flash"
    return "生图模型不可用"


def list_providers() -> list[dict[str, Any]]:
    """供前端展示的生图引擎列表：优先 Google Flow（Nano Banana 3 / 2.1），保留阿里云千问 / 魔搭 / 硅基流动备选。"""
    flow_ready = settings.gflow_configured
    ms_ready = settings.modelscope_image_configured
    ds_ready = settings.dashscope_image_configured
    sf_ready = settings.siliconflow_image_configured
    return [
        {
            "id": "google_flow",
            "name": "Google Flow · Nano Banana 3（旗舰推荐 · 参考图锁实物）" if flow_ready else "Google Flow · Nano Banana 3（未就绪）",
            "model": settings.GFLOW_IMAGE_MODEL or "nano3",
            "configured": flow_ready,
            "disabled": not flow_ready,
            "free": False,
            "supportsReferenceImage": True,
            "reason": "" if flow_ready else reason_unavailable("google_flow"),
            "note": "调用本机 Google Flow（Nano Banana 3 / 2.1）生成 3:4 品牌级商业海报，支持参考图高保真锁实物与中文排版",
        },
        {
            "id": "dashscope",
            "name": "阿里云千问 Qwen-Image-2.0（按量计费 · 参考图锁实物）" if ds_ready else "阿里云千问 Qwen-Image-2.0（未配 Key）",
            "model": settings.DASHSCOPE_IMAGE_MODEL or "qwen-image-2.0",
            "configured": ds_ready,
            "disabled": not ds_ready,
            "free": False,
            "supportsReferenceImage": True,
            "endpoint": f"{settings.dashscope_base_url}/services/aigc/multimodal-generation/generation",
            "reason": "" if ds_ready else reason_unavailable("dashscope"),
            "note": "传入商品实拍图保持同款外观并替换为商业摄影场景",
        },
        {
            "id": "modelscope",
            "name": "魔搭社区 Qwen-Image-Edit（参考图锁实物）" if ms_ready else "魔搭社区 Qwen-Image-Edit（未配令牌）",
            "model": settings.MODELSCOPE_IMAGE_MODEL or "Qwen/Qwen-Image-Edit",
            "configured": ms_ready,
            "disabled": not ms_ready,
            "free": False,
            "supportsReferenceImage": True,
            "reason": "" if ms_ready else reason_unavailable("modelscope"),
            "note": "魔搭社区 Qwen-Image-Edit 通道（按额度计次，支持参考图锁实物）",
        },
        {
            "id": "siliconflow",
            "name": "硅基流动 Qwen-Image-Edit（参考图锁实物）" if sf_ready else "硅基流动 Qwen-Image-Edit（未配 Key）",
            "model": settings.SILICONFLOW_IMAGE_MODEL or "Qwen/Qwen-Image-Edit",
            "configured": sf_ready,
            "disabled": not sf_ready,
            "free": False,
            "supportsReferenceImage": True,
            "endpoint": f"{settings.siliconflow_image_base_url}/images/generations",
            "reason": "" if sf_ready else reason_unavailable("siliconflow"),
            "note": "备用参考图编辑通道（复用 EMBEDDING_API_KEY）",
        },
    ]


def _normalize_ratio(ratio: str | None) -> str:
    r = (ratio or "9:16").strip()
    return r if r in VALID_RATIOS else "9:16"


def _save_verified_image(raw: bytes, prefix: str = "poster") -> dict[str, Any]:
    """用 PIL 真实解码校验图片并写入 UPLOAD_DIR，返回 URL 与尺寸。"""
    if len(raw) < MIN_VALID_IMAGE_BYTES:
        raise ImageGenError(f"生成的图片仅 {len(raw)} 字节，判定无效")
    try:
        img = Image.open(BytesIO(raw))
        img.load()
        width, height = img.size
        fmt = (img.format or "PNG").lower()
    except Exception as exc:
        raise ImageGenError(f"生成的图片无法解码: {exc}") from exc

    ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}.get(fmt, ".png")
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{prefix}-{uuid.uuid4().hex[:12]}{ext}"
    dest = settings.UPLOAD_DIR / filename
    dest.write_bytes(raw)
    return {
        "url": f"/uploads/{filename}",
        "filename": filename,
        "path": str(dest),
        "bytes": len(raw),
        "width": width,
        "height": height,
    }


def _redact(text: str) -> str:
    out = text
    for secret in (settings.gemini_api_key, settings.zhipu_image_api_key, settings.siliconflow_image_api_key):
        if secret:
            out = out.replace(secret, "[REDACTED]")
    return out


# ============================================================================
# Provider 1: 智谱 CogView-3-Flash（默认免费）
# ============================================================================

async def _generate_zhipu(
    prompt: str,
    ratio: str = "9:16",
    model: str | None = None,
) -> dict[str, Any]:
    if not settings.zhipu_image_configured:
        raise ImageNotConfigured(reason_unavailable("zhipu"))

    clean_prompt = (prompt or "").strip()[:MAX_PROMPT_CHARS_ZHIPU]
    if not clean_prompt:
        raise ImageGenError("生图提示词不能为空")

    use_model = (model or settings.IMAGE_MODEL or "cogview-3-flash").strip()
    norm_ratio = _normalize_ratio(ratio)
    size = RATIO_TO_ZHIPU_SIZE.get(norm_ratio, "768x1344")

    url = f"{settings.image_base_url}/images/generations"
    headers = {
        "Authorization": f"Bearer {settings.zhipu_image_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": use_model,
        "prompt": clean_prompt,
        "size": size,
    }

    last_exc: Exception | None = None
    data: dict[str, Any] = {}
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=max(settings.IMAGE_TIMEOUT, 60.0), follow_redirects=True) as http:
                resp = await http.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                last_exc = None
                break
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            code = exc.response.status_code if exc.response is not None else 0
            if code in {429, 500, 502, 503, 504} and attempt == 0:
                await asyncio.sleep(2.5)
                continue
            body = _redact(exc.response.text[:320] if exc.response is not None else "")
            raise ImageGenError(f"智谱免费生图失败 ({code}): {body}") from exc
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(2.0)
                continue
            raise ImageGenError(f"智谱免费生图请求失败: {_redact(str(exc))}") from exc

    if last_exc is not None:
        raise ImageGenError(f"智谱免费生图失败: {_redact(str(last_exc))}")

    items = data.get("data") or []
    first = items[0] if isinstance(items, list) and items else {}
    img_url = str(first.get("url") or "")
    b64_data = str(first.get("b64_json") or "")

    if b64_data:
        try:
            raw = base64.b64decode(b64_data)
        except Exception as exc:
            raise ImageGenError(f"智谱返回 base64 解码失败: {exc}") from exc
    elif img_url:
        try:
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
                dl = await http.get(img_url)
                dl.raise_for_status()
                raw = dl.content
        except Exception as exc:
            raise ImageGenError(f"下载智谱生成的海报失败: {exc}") from exc
    else:
        raise ImageGenError(f"智谱生图未返回图片地址: {str(data)[:240]}")

    saved = _save_verified_image(raw, prefix="poster")
    return {
        **saved,
        "sourceUrl": img_url,
        "provider": "zhipu",
        "model": use_model,
        "ratio": norm_ratio,
        "size": size,
    }


# ============================================================================
# Provider 1b: 硅基流动 SiliconFlow（Qwen/Qwen-Image-Edit 参考图锁同款）
# ============================================================================

def _prepare_ref_data_uri(ref_bytes: bytes, fallback_mime: str = "image/jpeg") -> str:
    """将参考图压缩到合理尺寸（长边<=1280 JPEG）转 data URI，避免请求体过大超时。"""
    try:
        img = Image.open(BytesIO(ref_bytes))
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            bg.alpha_composite(rgba)
            img = bg.convert("RGB")
        else:
            img = img.convert("RGB")
        if max(img.size) > 1280:
            img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
        return f"data:image/jpeg;base64,{b64}"
    except Exception:  # noqa: BLE001
        b64 = base64.b64encode(ref_bytes).decode("utf-8")
        return f"data:{fallback_mime or 'image/jpeg'};base64,{b64}"


async def _generate_siliconflow(
    prompt: str,
    ratio: str = "9:16",
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    if not settings.siliconflow_image_configured:
        raise ImageNotConfigured(reason_unavailable("siliconflow"))

    use_model = (model or settings.SILICONFLOW_IMAGE_MODEL or "Qwen/Qwen-Image-Edit").strip()
    is_edit = "edit" in use_model.lower()
    raw_prompt = (prompt or "").strip()
    if not raw_prompt:
        raise ImageGenError("生图提示词不能为空")

    # 精炼纯净的编辑前缀（一步到位旗舰海报不重复套壳且不屏蔽中文排版文字）
    is_native_poster = _is_native_poster_prompt(raw_prompt)
    is_human_scene = any(
        k in raw_prompt
        for k in ("真人", "人物", "模特", "员工", "白领", "手持", "使用", "睡觉", "午休", "微笑", "剧照", "女", "男")
    )
    if is_edit and reference_image_bytes and not is_native_poster and "保留图中商品" not in raw_prompt and "彻底清除" not in raw_prompt:
        if is_human_scene:
            clean_prompt = (
                "保留图中商品的外观和颜色，去除原图文字与白底，按以下画面重新构图，生成真实人物自然使用这件商品的电影感实拍剧照："
                + raw_prompt
            )[:MAX_PROMPT_CHARS_SILICONFLOW]
        else:
            clean_prompt = (
                "保留图中商品原本的外观、颜色、形状和材质细节，彻底去除原图中的文字、边框和旧背景，将这件商品自然融入以下商业摄影场景，带真实接触投影与自然光影："
                + raw_prompt
            )[:MAX_PROMPT_CHARS_SILICONFLOW]
    else:
        clean_prompt = raw_prompt[:MAX_PROMPT_CHARS_SILICONFLOW]

    norm_ratio = _normalize_ratio(ratio)
    image_size = RATIO_TO_SILICONFLOW_SIZE.get(norm_ratio, "928x1664")

    url = f"{settings.siliconflow_image_base_url}/images/generations"
    headers = {
        "Authorization": f"Bearer {settings.siliconflow_image_api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": use_model,
        "prompt": clean_prompt,
        "negative_prompt": POSTER_NEGATIVE_PROMPT if is_native_poster else DEFAULT_NEGATIVE_PROMPT,
        "image_size": image_size,
        "batch_size": 1,
    }
    if reference_image_bytes and is_edit:
        payload["image"] = _prepare_ref_data_uri(reference_image_bytes, reference_mime)
    elif is_edit:
        logger.warning("Qwen-Image-Edit called without reference image; proceeding text-only")

    last_exc: Exception | None = None
    data: dict[str, Any] = {}
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=max(settings.IMAGE_TIMEOUT, 90.0), follow_redirects=True) as http:
                resp = await http.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                last_exc = None
                break
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            code = exc.response.status_code if exc.response is not None else 0
            if code in {429, 500, 502, 503, 504} and attempt == 0:
                await asyncio.sleep(2.5)
                continue
            body = _redact(exc.response.text[:320] if exc.response is not None else "")
            raise ImageGenError(f"硅基流动生图失败 ({code}): {body}") from exc
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(2.0)
                continue
            raise ImageGenError(f"硅基流动生图请求失败: {_redact(str(exc))}") from exc

    if last_exc is not None:
        raise ImageGenError(f"硅基流动生图失败: {_redact(str(last_exc))}")

    items = data.get("images") or data.get("data") or []
    first = items[0] if isinstance(items, list) and items else {}
    img_url = str(first.get("url") or "")
    b64_data = str(first.get("b64_json") or "")

    if b64_data:
        try:
            raw = base64.b64decode(b64_data)
        except Exception as exc:
            raise ImageGenError(f"硅基流动返回 base64 解码失败: {exc}") from exc
    elif img_url:
        try:
            async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
                dl = await http.get(img_url)
                dl.raise_for_status()
                raw = dl.content
        except Exception as exc:
            raise ImageGenError(f"下载硅基流动生成的海报失败: {exc}") from exc
    else:
        raise ImageGenError(f"硅基流动生图未返回图片地址: {str(data)[:240]}")

    saved = _save_verified_image(raw, prefix="poster")
    return {
        **saved,
        "sourceUrl": img_url,
        "provider": "siliconflow",
        "model": use_model,
        "ratio": norm_ratio,
        "size": image_size,
    }


# ============================================================================
# Provider 2: Google Gemini Interactions API（可选，需结算）
# ============================================================================

def _extract_google_image(data: dict[str, Any]) -> str | None:
    candidates: list[dict[str, Any]] = []
    for key in ("output_image", "outputImage"):
        val = data.get(key)
        if isinstance(val, dict):
            candidates.append(val)

    outputs = data.get("outputs")
    if isinstance(outputs, list):
        for item in outputs:
            if isinstance(item, dict):
                candidates.append(item)

    steps = data.get("steps")
    if isinstance(steps, list):
        for step in reversed(steps):
            if not isinstance(step, dict):
                continue
            content = step.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        candidates.append(block)

    for block in candidates:
        btype = str(block.get("type") or "").lower()
        mime = str(block.get("mime_type") or block.get("mimeType") or "").lower()
        if btype == "image" or mime.startswith("image/"):
            b64 = block.get("data") or block.get("bytesBase64Encoded")
            if b64:
                return str(b64)
    return None


async def _generate_google(
    prompt: str,
    ratio: str = "9:16",
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    if not settings.google_image_configured:
        raise ImageNotConfigured(reason_unavailable("google"))

    clean_prompt = (prompt or "").strip()[:MAX_PROMPT_CHARS_GOOGLE]
    if not clean_prompt:
        raise ImageGenError("生图提示词不能为空")

    use_model = (model or settings.GEMINI_IMAGE_MODEL or "gemini-nano-banana-2.1").strip()
    norm_ratio = _normalize_ratio(ratio)

    if reference_image_bytes:
        input_payload: Any = [
            {
                "type": "image",
                "mime_type": reference_mime or "image/jpeg",
                "data": base64.b64encode(reference_image_bytes).decode("utf-8"),
            },
            {"type": "text", "text": clean_prompt},
        ]
    else:
        input_payload = clean_prompt

    payload = {
        "model": use_model,
        "input": input_payload,
        "response_format": {
            "type": "image",
            "aspect_ratio": norm_ratio,
        },
    }

    url = f"{settings.gemini_base_url}/v1beta/interactions"
    headers = {
        "x-goog-api-key": settings.gemini_api_key,
        "Content-Type": "application/json",
    }

    try:
        async with _make_client(timeout=max(settings.IMAGE_TIMEOUT, 90.0)) as http:
            resp = await http.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        body = _redact(exc.response.text[:360] if exc.response is not None else "")
        code = exc.response.status_code if exc.response is not None else 0
        if code == 429 and ("limit: 0" in body or "free tier" in body.lower()):
            raise ImageGenError(
                f"Google {use_model} 在当前免费层配额为 0（需要绑定海外结算账号）。"
                "请切换生图引擎为「智谱 CogView-3-Flash（免费推荐）」即可免费生成海报。"
            ) from exc
        raise ImageGenError(f"Google Gemini 生图失败 ({code}): {body}") from exc
    except Exception as exc:
        raise ImageGenError(f"Google Gemini 生图请求失败: {_redact(str(exc))}") from exc

    b64 = _extract_google_image(data)
    if not b64:
        raise ImageGenError(f"Google Gemini 生图响应未包含图片数据: {str(data)[:240]}")

    try:
        raw = base64.b64decode(b64)
    except Exception as exc:
        raise ImageGenError(f"解码 Google 图片失败: {exc}") from exc

    saved = _save_verified_image(raw, prefix="poster")
    return {
        **saved,
        "sourceUrl": "",
        "provider": "google",
        "model": use_model,
        "ratio": norm_ratio,
        "size": norm_ratio,
    }


# ============================================================================
# Provider 0: 阿里云千问 AI 平台（qwen-image-edit 参考图编辑 / qwen-image 纯文生图）
# ============================================================================

def _extract_dashscope_image_url(data: dict[str, Any]) -> str:
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    choices = output.get("choices")
    if isinstance(choices, list):
        for ch in choices:
            msg = ch.get("message") if isinstance(ch, dict) else None
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("image"):
                        return str(part["image"]).strip()
    results = output.get("results")
    if isinstance(results, list):
        for r in results:
            if isinstance(r, dict) and r.get("url"):
                return str(r["url"]).strip()
    return ""


async def _generate_dashscope(
    prompt: str,
    ratio: str = "9:16",
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """调用阿里云千问原生多模态生图/编辑接口（直接复用 DASHSCOPE_API_KEY）。"""
    if not settings.dashscope_image_configured:
        raise ImageNotConfigured(reason_unavailable("dashscope"))

    raw_prompt = (prompt or "").strip()
    if not raw_prompt:
        raise ImageGenError("生图提示词不能为空")

    norm_ratio = _normalize_ratio(ratio)
    dash_size = RATIO_TO_DASHSCOPE_SIZE.get(norm_ratio, "928*1664")

    is_native_poster = _is_native_poster_prompt(raw_prompt)
    if reference_image_bytes:
        use_model = (model or settings.DASHSCOPE_IMAGE_MODEL or "qwen-image-2.0").strip()
        is_human_scene = any(
            k in raw_prompt
            for k in ("真人", "人物", "模特", "员工", "白领", "手持", "使用", "睡觉", "午休", "微笑", "剧照", "女", "男")
        )
        if is_native_poster or "保留图中商品" in raw_prompt or "彻底清除" in raw_prompt:
            clean_prompt = raw_prompt[:MAX_PROMPT_CHARS_DASHSCOPE]
        elif is_human_scene:
            clean_prompt = (
                "保留图中商品的外观和颜色，去除原图文字与白底，按以下画面重新构图，生成真实人物自然使用这件商品的电影感实拍剧照："
                + raw_prompt
            )[:MAX_PROMPT_CHARS_DASHSCOPE]
        else:
            clean_prompt = (
                "保留图中商品原本的外观、颜色、形状和材质细节，彻底去除原图中的文字、边框和旧背景，将这件商品自然融入以下商业摄影场景，带真实接触投影与自然光影："
                + raw_prompt
            )[:MAX_PROMPT_CHARS_DASHSCOPE]
        data_uri = _prepare_ref_data_uri(reference_image_bytes, reference_mime)
        content_parts: list[dict[str, Any]] = [
            {"image": data_uri},
            {"text": clean_prompt},
        ]
    else:
        # 痛点镜等无参考图场景直接走千问图文一体模型 qwen-image-2.0
        explicit = (model or "").strip()
        use_model = (
            explicit
            if explicit and "edit" not in explicit.lower()
            else (settings.DASHSCOPE_T2I_MODEL or "qwen-image-2.0")
        )
        clean_prompt = raw_prompt[:MAX_PROMPT_CHARS_DASHSCOPE]
        content_parts = [{"text": clean_prompt}]

    url = f"{settings.dashscope_base_url}/services/aigc/multimodal-generation/generation"
    headers = {
        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
        "Content-Type": "application/json",
    }

    def _make_payload(include_size: bool) -> dict[str, Any]:
        params: dict[str, Any] = {
            "n": 1,
            "negative_prompt": POSTER_NEGATIVE_PROMPT if is_native_poster else DEFAULT_NEGATIVE_PROMPT,
            "prompt_extend": not is_native_poster,
            "watermark": False,
        }
        if include_size:
            params["size"] = dash_size
        return {
            "model": use_model,
            "input": {"messages": [{"role": "user", "content": content_parts}]},
            "parameters": params,
        }

    data: dict[str, Any] = {}
    include_size = True
    fallback_model_tried = False
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=max(settings.IMAGE_TIMEOUT, 90.0), follow_redirects=True) as http:
                resp = await http.post(url, headers=headers, json=_make_payload(include_size))
                if resp.status_code == 400 and include_size and reference_image_bytes:
                    # 部分模型版本自动继承参考图尺寸，不接受自定义 size，自动回退重试
                    include_size = False
                    continue
                if (
                    resp.status_code == 404
                    and not fallback_model_tried
                    and use_model != "qwen-image-2.0"
                    and "model not exist" in (resp.text or "").lower()
                ):
                    # 旧配置若仍写了 qwen-image-edit / qwen-image，自动平滑切换到 qwen-image-2.0
                    logger.warning("DashScope image model %s returned 404; falling back to qwen-image-2.0", use_model)
                    use_model = "qwen-image-2.0"
                    fallback_model_tried = True
                    continue
                resp.raise_for_status()
                data = resp.json()
                last_exc = None
                break
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            code = exc.response.status_code if exc.response is not None else 0
            if code in {429, 500, 502, 503, 504} and attempt == 0:
                await asyncio.sleep(2.5)
                continue
            body = _redact(exc.response.text[:320] if exc.response is not None else "")
            raise ImageGenError(f"阿里云千问生图失败 ({code}): {body}") from exc
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(2.0)
                continue
            raise ImageGenError(f"阿里云千问生图请求失败: {_redact(str(exc))}") from exc

    if last_exc is not None:
        raise ImageGenError(f"阿里云千问生图失败: {_redact(str(last_exc))}")

    img_url = _extract_dashscope_image_url(data)
    if not img_url:
        raise ImageGenError(f"阿里云千问生图未返回图片地址: {str(data)[:260]}")

    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
            dl = await http.get(img_url)
            dl.raise_for_status()
            raw = dl.content
    except Exception as exc:
        raise ImageGenError(f"下载阿里云千问海报失败: {exc}") from exc

    saved = _save_verified_image(raw, prefix="poster")
    return {
        **saved,
        "sourceUrl": img_url,
        "provider": "dashscope",
        "model": use_model,
        "ratio": norm_ratio,
        "size": dash_size,
    }


# ============================================================================
# Provider 0a: 魔搭社区 ModelScope（完全免费 · 每日刷新额度 · Qwen/Qwen-Image-Edit）
# ============================================================================

def _extract_modelscope_image_url(data: dict[str, Any]) -> str:
    for key in ("output_images", "images", "data"):
        arr = data.get(key)
        if isinstance(arr, list) and arr:
            first = arr[0]
            if isinstance(first, str) and first.strip():
                return first.strip()
            if isinstance(first, dict):
                cand = str(first.get("url") or first.get("image") or "").strip()
                if cand:
                    return cand
    return ""


async def _generate_modelscope(
    prompt: str,
    ratio: str = "3:4",
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """调用魔搭社区 API-Inference 免费异步生图/编辑接口（Qwen/Qwen-Image-Edit / Qwen-Image）。"""
    if not settings.modelscope_image_configured:
        raise ImageNotConfigured(reason_unavailable("modelscope"))

    raw_prompt = (prompt or "").strip()
    if not raw_prompt:
        raise ImageGenError("生图提示词不能为空")

    norm_ratio = _normalize_ratio(ratio)
    ms_size = RATIO_TO_SILICONFLOW_SIZE.get(norm_ratio, "1140x1472")
    is_native_poster = _is_native_poster_prompt(raw_prompt)

    if reference_image_bytes:
        use_model = (model or settings.MODELSCOPE_IMAGE_MODEL or "Qwen/Qwen-Image-Edit").strip()
        if is_native_poster or "保留图中商品" in raw_prompt or "彻底去除" in raw_prompt or "彻底清除" in raw_prompt:
            clean_prompt = raw_prompt[:MAX_PROMPT_CHARS_MODELSCOPE]
        else:
            clean_prompt = (
                "彻底去除原图中的促销文字、横幅、边框和旧背景，严格保留图中商品原本的外观、颜色、形状和材质细节，融入以下高级商业摄影场景："
                + raw_prompt
            )[:MAX_PROMPT_CHARS_MODELSCOPE]
        payload: dict[str, Any] = {
            "model": use_model,
            "prompt": clean_prompt,
            "image_url": [_prepare_ref_data_uri(reference_image_bytes, reference_mime)],
            "size": ms_size,
        }
    else:
        explicit = (model or "").strip()
        use_model = (
            explicit
            if explicit and "edit" not in explicit.lower()
            else (settings.MODELSCOPE_T2I_MODEL or "Qwen/Qwen-Image")
        )
        clean_prompt = raw_prompt[:MAX_PROMPT_CHARS_MODELSCOPE]
        payload = {
            "model": use_model,
            "prompt": clean_prompt,
            "size": ms_size,
        }

    base = (settings.MODELSCOPE_BASE_URL or "https://api-inference.modelscope.cn/v1").rstrip("/")
    submit_url = f"{base}/images/generations"
    submit_headers = {
        "Authorization": f"Bearer {settings.MODELSCOPE_API_KEY}",
        "Content-Type": "application/json",
        "X-ModelScope-Async-Mode": "true",
    }

    try:
        async with httpx.AsyncClient(timeout=max(settings.IMAGE_TIMEOUT, 60.0), follow_redirects=True) as http:
            resp = await http.post(submit_url, headers=submit_headers, json=payload)
            if resp.status_code == 400 and "size" in payload:
                # 若特定版本不接受自定义 size，去掉 size 自动重试一次
                payload.pop("size", None)
                resp = await http.post(submit_url, headers=submit_headers, json=payload)
            if resp.status_code == 429:
                raise ImageGenError("魔搭社区今日免费生图额度已达上限（次日 0 点自动刷新，绝不扣费）")
            resp.raise_for_status()
            submit_data = resp.json()
    except ImageGenError:
        raise
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code if exc.response is not None else 0
        body = _redact(exc.response.text[:320] if exc.response is not None else "")
        raise ImageGenError(f"魔搭免费生图提交失败 ({code}): {body}") from exc
    except Exception as exc:
        raise ImageGenError(f"魔搭免费生图请求失败: {_redact(str(exc))}") from exc

    img_url = _extract_modelscope_image_url(submit_data)
    if not img_url:
        task_id = str(submit_data.get("task_id") or "").strip()
        if not task_id:
            raise ImageGenError(f"魔搭生图未返回 task_id: {str(submit_data)[:240]}")

        poll_url = f"{base}/tasks/{task_id}"
        poll_headers = {
            "Authorization": f"Bearer {settings.MODELSCOPE_API_KEY}",
            "X-ModelScope-Task-Type": "image_generation",
        }
        # 魔搭异步结果“阅后即焚”：首次轮询拿到 SUCCEED 必须立刻提取 URL 并跳出；高峰期排队可达 2~3 分钟，放宽至 300s
        async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as http:
            for _ in range(100):
                await asyncio.sleep(3.0)
                pr = await http.get(poll_url, headers=poll_headers)
                if pr.status_code == 429:
                    raise ImageGenError("魔搭社区今日免费额度触发流控，请稍后再试")
                if pr.status_code >= 400:
                    raise ImageGenError(f"魔搭生图轮询失败 ({pr.status_code}): {_redact(pr.text[:260])}")
                pdata = pr.json()
                st = str(pdata.get("task_status") or pdata.get("status") or "").upper()
                if st in {"SUCCEED", "SUCCESS", "SUCCEEDED"}:
                    img_url = _extract_modelscope_image_url(pdata)
                    break
                if st in {"FAILED", "ERROR", "CANCELED"}:
                    err_info = pdata.get("errors") or pdata.get("message") or st
                    raise ImageGenError(f"魔搭免费生图失败：{str(err_info)[:240]}")

    if not img_url:
        raise ImageGenError("魔搭免费生图超时或未返回图片地址，请重试")

    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
            dl = await http.get(img_url)
            dl.raise_for_status()
            raw = dl.content
    except Exception as exc:
        raise ImageGenError(f"下载魔搭免费海报失败: {exc}") from exc

    saved = _save_verified_image(raw, prefix="poster")
    return {
        **saved,
        "sourceUrl": img_url,
        "provider": "modelscope",
        "model": use_model,
        "ratio": norm_ratio,
        "size": ms_size,
    }


# ============================================================================
# Provider 0: Google Flow CLI (Nano Banana 3 / 2.1)
# ============================================================================

def _run_gflow_image_sync(
    prompt: str,
    ratio: str,
    use_model: str,
    reference_image_bytes: bytes | None,
) -> dict[str, Any]:
    if not settings.gflow_configured:
        raise ImageNotConfigured(reason_unavailable("google_flow"))
    norm_ratio = _normalize_ratio(ratio)
    clean_model = use_model.replace("google-flow/", "").strip() or "nano3"
    if clean_model not in {"nano3", "nano2", "nano2-lite"}:
        clean_model = "nano3"

    with _GFLOW_IMAGE_LOCK, tempfile.TemporaryDirectory(prefix="gflow_img_") as tmp:
        tmp_dir = Path(tmp)
        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        cmd = [settings.GFLOW_BIN or "gflow", "image"]
        if reference_image_bytes:
            ref_file = tmp_dir / "ref.jpg"
            ref_file.write_bytes(reference_image_bytes)
            cmd.extend(["i2i", prompt, "--ref", str(ref_file)])
        else:
            cmd.extend(["t2i", prompt])

        cmd.extend([
            "--model", clean_model,
            "--aspect", norm_ratio,
            "-n", "1",
            "--out", str(out_dir),
            "--json",
        ])
        if settings.GFLOW_PROJECT_ID:
            cmd.extend(["--project", settings.GFLOW_PROJECT_ID])
        if settings.GFLOW_PROFILE:
            cmd.extend(["--profile", settings.GFLOW_PROFILE])

        env = os.environ.copy()
        env["GFLOW_CLI_UPDATE_CHECK"] = "0"
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env=env,
        )
        cands = [
            p for p in out_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and p.stat().st_size > MIN_VALID_IMAGE_BYTES
        ]
        if proc.returncode != 0 or not cands:
            raise ImageGenError(
                f"Google Flow 生图失败 (rc={proc.returncode}): {(proc.stderr or proc.stdout)[-300:]}"
            )
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        saved = _save_verified_image(cands[0].read_bytes(), prefix="flow-poster")
        return {
            **saved,
            "provider": "google_flow",
            "model": f"google-flow/{clean_model}",
            "ratio": norm_ratio,
            "size": f"{saved['width']}x{saved['height']}",
        }


async def _generate_google_flow(
    prompt: str,
    ratio: str = "3:4",
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
) -> dict[str, Any]:
    use_model = (model or settings.GFLOW_IMAGE_MODEL or "nano3").strip()
    return await asyncio.to_thread(
        _run_gflow_image_sync, prompt, ratio, use_model, reference_image_bytes
    )


# ============================================================================
# 统一调度入口
# ============================================================================

async def generate(
    prompt: str,
    ratio: str = "9:16",
    provider: str | None = None,
    model: str | None = None,
    reference_image_bytes: bytes | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    target = resolve_provider(provider, model)
    if target == "google_flow":
        return await _generate_google_flow(
            prompt,
            ratio=ratio,
            model=model,
            reference_image_bytes=reference_image_bytes,
        )
    if target == "modelscope":
        return await _generate_modelscope(
            prompt,
            ratio=ratio,
            model=model,
            reference_image_bytes=reference_image_bytes,
            reference_mime=reference_mime,
        )
    if target == "dashscope":
        return await _generate_dashscope(
            prompt,
            ratio=ratio,
            model=model,
            reference_image_bytes=reference_image_bytes,
            reference_mime=reference_mime,
        )
    if target == "siliconflow":
        return await _generate_siliconflow(
            prompt,
            ratio=ratio,
            model=model,
            reference_image_bytes=reference_image_bytes,
            reference_mime=reference_mime,
        )
    if target == "google":
        return await _generate_google(
            prompt,
            ratio=ratio,
            model=model,
            reference_image_bytes=reference_image_bytes,
            reference_mime=reference_mime,
        )
    return await _generate_zhipu(prompt, ratio=ratio, model=model)


async def generate_clean_reference(
    image_bytes: bytes,
    product_title: str = "",
    ratio: str = "9:16",
    provider: str | None = None,
    model: str | None = None,
    reference_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """商品原图去字锁外观：洗掉 1688/拼多多原图上的促销文字、横幅与水印，保留真实商品置于无字棚拍背景。"""
    if not image_bytes:
        raise ImageGenError("商品原图为空，无法生成无字参考图")

    explicit = (provider or "").strip().lower()
    if explicit in {"modelscope", "dashscope", "siliconflow", "google"} and is_provider_configured(explicit):
        target = explicit
    elif settings.modelscope_image_configured:
        target = "modelscope"
    elif settings.dashscope_image_configured:
        target = "dashscope"
    elif settings.siliconflow_image_configured:
        target = "siliconflow"
    elif settings.google_image_configured and settings.GEMINI_BILLING_ENABLED:
        target = "google"
    else:
        raise ImageNotConfigured(
            "生成无字参考图需要支持参考图编辑的模型（魔搭免费 Qwen-Image-Edit / 阿里云千问 / 硅基流动）："
            "请在 server/.env 配置 MODELSCOPE_API_KEY 或 DASHSCOPE_API_KEY"
        )

    title_hint = (product_title or "该商品").strip()[:30]
    clean_prompt = (
        f"彻底清除图中所有促销文字、标语、横幅、水印和边框；"
        f"保留图中「{title_hint}」原本的颜色、材质、轮廓和所有结构细节完全不变，"
        "将这件干净完整的商品居中放在极简浅灰棚拍柔光台面上，自然接触投影，画面干净无字。"
    )
    res = await generate(
        clean_prompt,
        ratio=ratio,
        provider=target,
        model=model,
        reference_image_bytes=image_bytes,
        reference_mime=reference_mime,
    )
    # 重命名为 clean-ref-*.jpg 方便渲染层与海报层明确识别这是“已去字高清标准参考图”
    src_path = Path(res["path"])
    clean_name = f"clean-ref-{uuid.uuid4().hex[:12]}{src_path.suffix or '.jpg'}"
    clean_path = settings.UPLOAD_DIR / clean_name
    try:
        src_path.replace(clean_path)
        res["filename"] = clean_name
        res["path"] = str(clean_path)
        res["url"] = f"/uploads/{clean_name}"
    except OSError:
        pass
    return res
