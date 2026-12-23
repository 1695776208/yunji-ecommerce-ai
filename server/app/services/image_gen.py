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
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from app.config import settings

logger = logging.getLogger(__name__)

VALID_PROVIDERS = ("zhipu", "siliconflow", "google")
VALID_RATIOS = ("9:16", "16:9", "1:1", "3:4")
MIN_VALID_IMAGE_BYTES = 2048
MAX_PROMPT_CHARS_ZHIPU = 900
MAX_PROMPT_CHARS_SILICONFLOW = 1500
MAX_PROMPT_CHARS_GOOGLE = 2000

RATIO_TO_ZHIPU_SIZE: dict[str, str] = {
    "9:16": "768x1344",
    "16:9": "1344x768",
    "1:1": "1024x1024",
    "3:4": "864x1152",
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
    if m.startswith("cogview"):
        return "zhipu"
    if "qwen-image" in m or "kolors" in m or m.startswith("black-forest-labs/"):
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
    if provider == "google":
        return settings.GEMINI_IMAGE_MODEL or "gemini-nano-banana-2.1"
    if provider == "siliconflow":
        return settings.SILICONFLOW_IMAGE_MODEL or "Qwen/Qwen-Image-Edit"
    return settings.IMAGE_MODEL or "cogview-3-flash"


def is_provider_configured(provider: str) -> bool:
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
    if p == "siliconflow":
        if not settings.siliconflow_image_api_key:
            return "未配置硅基流动密钥：请在 server/.env 填写 SILICONFLOW_IMAGE_API_KEY 或 EMBEDDING_API_KEY"
        return "未配置硅基流动生图模型：请在 server/.env 填写 SILICONFLOW_IMAGE_MODEL=Qwen/Qwen-Image-Edit"
    if p == "google":
        if not settings.gemini_api_key:
            return "未配置 Google Gemini 密钥（GEMINI_API_KEY）；如无海外结算账号建议直接使用免费「智谱 CogView-3-Flash」"
        return "未配置 Google 生图模型（GEMINI_IMAGE_MODEL）"
    if not settings.zhipu_image_api_key:
        return "未配置智谱密钥：请在 server/.env 填写 IMAGE_API_KEY 或 VISION_API_KEY（免费可用 cogview-3-flash）"
    if not settings.IMAGE_MODEL:
        return "未配置智谱生图模型：请在 server/.env 填写 IMAGE_MODEL=cogview-3-flash（免费）"
    return "生图模型不可用"


def list_providers() -> list[dict[str, Any]]:
    google_ready = settings.google_image_configured and settings.GEMINI_BILLING_ENABLED
    sf_ready = settings.siliconflow_image_configured
    return [
        {
            "id": "zhipu",
            "name": "智谱 CogView-3-Flash（免费推荐）",
            "model": settings.IMAGE_MODEL or "cogview-3-flash",
            "configured": settings.zhipu_image_configured,
            "disabled": not settings.zhipu_image_configured,
            "free": True,
            "supportsReferenceImage": False,
            "endpoint": f"{settings.image_base_url}/images/generations",
            "reason": "" if settings.zhipu_image_configured else reason_unavailable("zhipu"),
            "note": "智谱免费生图，国内直连无需充值；已启用外观锚点 + 统一影调 + 特写防漂移加固",
        },
        {
            "id": "siliconflow",
            "name": "硅基流动 Qwen-Image-Edit（参考图锁同款 · 按张计费）" if sf_ready else "硅基流动 Qwen-Image-Edit（未配 Key）",
            "model": settings.SILICONFLOW_IMAGE_MODEL or "Qwen/Qwen-Image-Edit",
            "configured": sf_ready,
            "disabled": not sf_ready,
            "free": False,
            "supportsReferenceImage": True,
            "endpoint": f"{settings.siliconflow_image_base_url}/images/generations",
            "reason": "" if sf_ready else reason_unavailable("siliconflow"),
            "note": "可选付费通道：直接传入商品实拍图做参考图编辑，锁定同款颜色/材质/外观（复用 EMBEDDING_API_KEY）",
        },
        {
            "id": "google",
            "name": "Google Nano Banana 2.1（未绑结算 · 暂不可用）" if not google_ready else "Google Nano Banana 2.1",
            "model": settings.GEMINI_IMAGE_MODEL or "gemini-nano-banana-2.1",
            "configured": google_ready,
            "disabled": not google_ready,
            "free": False,
            "supportsReferenceImage": True,
            "endpoint": f"{settings.gemini_base_url}/v1beta/interactions",
            "reason": "" if google_ready else "Google Free Tier 生图配额为 0；绑定结算后将 server/.env 的 GEMINI_BILLING_ENABLED 设为 true 即可开启",
            "note": "Google Gemini 官方生图（支持参考图）；Free Tier 配额为 0，绑定结算账号后可随时切换使用",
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

    # 参考图编辑模式下显式强调保留原图商品主体（颜色/材质/结构 100% 不变）
    if is_edit and reference_image_bytes and "保持参考图" not in raw_prompt:
        clean_prompt = (
            "严格保持参考图中这件商品的颜色、材质、纹理、款式与全部结构细节完全不变，绝不换色或换款；"
            "仅根据以下描述更换拍摄场景、角度、光影与氛围，生成高质量商业实拍图："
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
