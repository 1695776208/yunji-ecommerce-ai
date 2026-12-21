"""多引擎视频生成适配器：Google Gemini API / Veo + 智谱 CogVideoX 兜底。

支持三种引擎（provider）：
1. google（推荐，默认）：Google Gemini Interactions API（/v1beta/interactions）
   - 默认模型：gemini-omni-1.2-flash
   - 支持 9:16 / 16:9 / 1:1、3–15s、720p/1080p/4k、参考图保真商品、异步后台轮询
2. google_veo：Google Veo 3.1 predictLongRunning 协议（兼容 Veo 网关/代理）
   - 默认模型：veo-3.1-fast-generate-001
3. zhipu（兜底）：智谱 CogVideoX 异步任务接口
   - 免费 cogvideox-flash（并发 1），付费 cogvideox-3

设计原则：
- 未配置对应通道的密钥/模型时抛出 VideoNotConfigured，绝不返回假视频；
- 所有外部网络请求统一走 _make_client()，自动支持 VIDEO_PROXY（方便国内访问 Google）。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

MAX_PROMPT_CHARS_ZHIPU = 512
MAX_PROMPT_CHARS_GOOGLE = 2000
MIN_VALID_BYTES = 1024  # 小于 1KB 视为下载失败 / 空文件

VALID_PROVIDERS = ("google", "google_veo", "zhipu")
VALID_ASPECT_RATIOS = ("9:16", "16:9")
VALID_GOOGLE_RESOLUTIONS = ("360p", "720p", "1080p", "4k")


class VideoNotConfigured(RuntimeError):
    """未配置视频模型或密钥。"""


class VideoGenError(RuntimeError):
    """提交、轮询或下载失败。"""


def _make_client(timeout: float = 120.0, follow_redirects: bool = True) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {
        "timeout": timeout,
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
    if m.startswith("gemini-"):
        return "google"
    if m.startswith("veo-"):
        return "google_veo"
    if m.startswith("cogvideo"):
        return "zhipu"
    return None


def resolve_provider(provider: str | None = None, model: str | None = None) -> str:
    """确定实际使用的视频引擎。优先级：显式 provider > 模型名前缀 > 全局激活通道。"""
    p = (provider or "").strip().lower()
    if p in VALID_PROVIDERS:
        return p
    inferred = _infer_provider_from_model(model)
    if inferred:
        return inferred
    return settings.active_video_provider


def default_model(provider: str) -> str:
    if provider == "google":
        return settings.GEMINI_VIDEO_MODEL or "gemini-omni-1.2-flash"
    if provider == "google_veo":
        return settings.GOOGLE_VEO_MODEL or "veo-3.1-fast-generate-001"
    return settings.VIDEO_MODEL or "cogvideox-flash"


def is_provider_configured(provider: str) -> bool:
    if provider == "google":
        return settings.google_video_configured
    if provider == "google_veo":
        return settings.google_veo_configured
    if provider == "zhipu":
        return settings.zhipu_video_configured
    return False


def is_configured(provider: str | None = None) -> bool:
    if provider and provider.strip().lower() in VALID_PROVIDERS:
        return is_provider_configured(provider.strip().lower())
    return settings.video_configured


def reason_unavailable(provider: str | None = None) -> str:
    p = resolve_provider(provider)
    if p in {"google", "google_veo"}:
        if not settings.gemini_api_key:
            return (
                "未配置 Google Gemini 密钥：请在 server/.env 填写 GEMINI_API_KEY"
                "（Google AI Studio 申请），国内环境可按需填写 VIDEO_PROXY 后重启"
            )
        return f"Google 视频模型未配置（请检查 server/.env 的 GEMINI_VIDEO_MODEL / GOOGLE_VEO_MODEL）"

    if not settings.zhipu_video_api_key:
        return "未配置智谱视频密钥：在 server/.env 填 VIDEO_API_KEY（或 VISION_API_KEY，同属智谱时复用）"
    if not settings.VIDEO_MODEL:
        return (
            "未配置智谱视频模型：在 server/.env 填 VIDEO_MODEL。免费可用 cogvideox-flash"
            "（最长 10 秒，并发 1）；付费可选 cogvideox-3（支持首尾帧）"
        )
    return "视频模型不可用"


def supports_reference_image(provider: str, model: str | None = None) -> bool:
    """强模型默认支持传商品参考图以保真商品主体；智谱免费版易乱加电商文字默认关闭。"""
    p = resolve_provider(provider, model)
    m = (model or default_model(p)).lower()
    if p in {"google", "google_veo"}:
        return True
    return "cogvideox-3" in m


def recommended_concurrency(provider: str, model: str | None = None) -> int:
    """智谱免费版严格单并发，其它付费/Google 通道按 VIDEO_CONCURRENCY 并发加速。"""
    p = resolve_provider(provider, model)
    m = (model or default_model(p)).lower()
    if p == "zhipu" and "flash" in m:
        return 1
    return max(1, min(settings.VIDEO_CONCURRENCY, 4))


def list_providers() -> list[dict[str, Any]]:
    """供前端展示全部支持的引擎、配置状态与能力标签（免费可用项置顶，未绑结算项置灰）。"""
    google_vid_ready = settings.google_video_configured and settings.GEMINI_BILLING_ENABLED
    google_veo_ready = settings.google_veo_configured and settings.GEMINI_BILLING_ENABLED
    billing_tip = "Google Free Tier 视频配额为 0；绑定结算后将 server/.env 的 GEMINI_BILLING_ENABLED 设为 true 即可开启"
    return [
        {
            "id": "zhipu",
            "name": "智谱 CogVideoX（免费推荐）",
            "model": settings.VIDEO_MODEL or "cogvideox-flash",
            "configured": settings.zhipu_video_configured,
            "disabled": not settings.zhipu_video_configured,
            "endpoint": settings.video_base_url,
            "resolution": settings.VIDEO_SIZE,
            "supportsReferenceImage": supports_reference_image("zhipu", settings.VIDEO_MODEL),
            "recommendedConcurrency": recommended_concurrency("zhipu", settings.VIDEO_MODEL),
            "reason": "" if settings.zhipu_video_configured else reason_unavailable("zhipu"),
            "note": "国内直连免费视频模型；配合免费海报派发到各镜头，自动以各镜海报作首帧进行图生视频（并发 1，串行稳出）",
        },
        {
            "id": "google",
            "name": "Google Gemini Omni（未绑结算 · 暂不可用）" if not google_vid_ready else "Google Gemini Omni",
            "model": settings.GEMINI_VIDEO_MODEL,
            "configured": google_vid_ready,
            "disabled": not google_vid_ready,
            "endpoint": f"{settings.gemini_base_url}/v1beta/interactions",
            "resolution": settings.GEMINI_VIDEO_RESOLUTION,
            "supportsReferenceImage": True,
            "recommendedConcurrency": recommended_concurrency("google"),
            "reason": "" if google_vid_ready else (billing_tip if settings.google_video_configured else reason_unavailable("google")),
            "note": "谷歌官方 Interactions API，支持 9:16 竖屏、参考图保真商品、3–15s 高清视频与原生音频",
        },
        {
            "id": "google_veo",
            "name": "Google Veo 3.1（未绑结算 · 暂不可用）" if not google_veo_ready else "Google Veo 3.1 (兼容网关)",
            "model": settings.GOOGLE_VEO_MODEL,
            "configured": google_veo_ready,
            "disabled": not google_veo_ready,
            "endpoint": f"{settings.gemini_base_url}/v1beta/models/{settings.GOOGLE_VEO_MODEL}:predictLongRunning",
            "resolution": settings.GEMINI_VIDEO_RESOLUTION,
            "supportsReferenceImage": True,
            "recommendedConcurrency": recommended_concurrency("google_veo"),
            "reason": "" if google_veo_ready else (billing_tip if settings.google_veo_configured else reason_unavailable("google_veo")),
            "note": "Veo 3.1 predictLongRunning 协议，适用于 Vertex/Veo 兼容网关",
        },
    ]


def _validate_video_file(dest: Path) -> int:
    size = dest.stat().st_size
    if size < MIN_VALID_BYTES:
        dest.unlink(missing_ok=True)
        raise VideoGenError(f"生成的视频仅 {size} 字节，判定无效")
    return size


async def _download_url(
    url: str,
    dest: Path,
    headers: dict[str, str] | None = None,
) -> Path:
    """流式下载远程视频文件，失败自动清理残缺文件。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        async with _make_client(timeout=180.0, follow_redirects=True) as http:
            async with http.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                with dest.open("wb") as f:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        f.write(chunk)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise VideoGenError(f"下载视频失败: {exc}") from exc

    _validate_video_file(dest)
    return dest


def _write_base64_video(b64_data: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        raw = base64.b64decode(b64_data)
        dest.write_bytes(raw)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise VideoGenError(f"解码视频数据失败: {exc}") from exc
    _validate_video_file(dest)
    return dest


# ============================================================================
# Provider 1: Google Gemini API — Interactions API (gemini-omni-1.2-flash)
# ============================================================================

def _google_headers() -> dict[str, str]:
    return {
        "x-goog-api-key": settings.gemini_api_key,
        "Content-Type": "application/json",
    }


def _clamp_google_duration(duration: float | None) -> str:
    sec = int(round(duration or 5.0))
    sec = max(3, min(15, sec))
    return f"{sec}s"


def _extract_interaction_video(data: dict[str, Any]) -> tuple[str | None, str | None]:
    """从 Interactions API 响应中提取 (inline_b64, uri)。

    兼容三种官方/SDK 常见返回位置：
    - steps[].content[] 中 type == "video"
    - outputs[] 中 type == "video"
    - output_video / outputVideo 顶层便捷对象
    """
    candidates: list[dict[str, Any]] = []

    for key in ("output_video", "outputVideo"):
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
        if btype == "video" or mime.startswith("video/"):
            b64 = block.get("data") or block.get("bytesBase64Encoded")
            uri = block.get("uri") or block.get("fileUri") or block.get("file_uri")
            if b64:
                return str(b64), None
            if uri:
                return None, str(uri)

    return None, None


async def _wait_google_file_active(uri: str, deadline: float) -> str:
    """若返回的是 Google Files API 资源，先等待其状态变为 ACTIVE，再给出下载地址。"""
    base = settings.gemini_base_url
    headers = {"x-goog-api-key": settings.gemini_api_key}

    file_id = ""
    if "/files/" in uri:
        tail = uri.split("/files/", 1)[1]
        file_id = tail.split(":", 1)[0].split("?", 1)[0].strip("/")

    if file_id:
        meta_url = f"{base}/v1beta/files/{file_id}"
        async with _make_client(timeout=60.0) as http:
            while time.monotonic() < deadline:
                try:
                    resp = await http.get(meta_url, headers=headers)
                    if resp.status_code == 200:
                        info = resp.json()
                        state = str(info.get("state") or "").upper()
                        if state in {"ACTIVE", ""}:
                            break
                        if state == "FAILED":
                            raise VideoGenError(f"Google 文件转码失败: {str(info)[:200]}")
                    else:
                        break
                except VideoGenError:
                    raise
                except Exception as exc:
                    logger.warning("google file status poll warning: %s", exc)
                    break
                await asyncio.sleep(2.0)

        if "alt=media" not in uri:
            return f"{base}/v1beta/files/{file_id}:download?alt=media"

    return uri


def _normalize_google_resolution(res: str | None) -> str:
    val = (res or "720p").strip().lower()
    return val if val in VALID_GOOGLE_RESOLUTIONS else "720p"


async def _generate_google_interactions(
    prompt: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    model: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 5.0,
) -> dict[str, Any]:
    if not settings.google_video_configured:
        raise VideoNotConfigured(reason_unavailable("google"))

    clean_prompt = (prompt or "").strip()[:MAX_PROMPT_CHARS_GOOGLE]
    if not clean_prompt and not image_bytes:
        raise VideoGenError("prompt 与 image 不能同时为空")

    use_model = (model or settings.GEMINI_VIDEO_MODEL or "gemini-omni-1.2-flash").strip()
    # Gemini Omni 1.2 Flash 原生支持 9:16 与 16:9；分镜为 1:1 时先出 9:16，再由 FFmpeg 裁成方形
    ratio = aspect_ratio if aspect_ratio in VALID_ASPECT_RATIOS else "9:16"
    resolution = _normalize_google_resolution(settings.GEMINI_VIDEO_RESOLUTION)

    if image_bytes:
        # 对齐官方 generate_video.py 顺序：先放参考图，再放文本提示词
        input_payload: Any = [
            {
                "type": "image",
                "data": base64.b64encode(image_bytes).decode("utf-8"),
                "mime_type": mime or "image/jpeg",
            },
            {"type": "text", "text": clean_prompt or "生成一段流畅的电商商品展示短视频"},
        ]
    else:
        input_payload = clean_prompt

    # 对齐官方 omni.md：不强加 background=true，直接等待响应以保留 delivery="uri"；
    # 若上游返回 in_progress 则自动转入轮询兼容。
    payload: dict[str, Any] = {
        "model": use_model,
        "input": input_payload,
        "response_format": {
            "type": "video",
            "delivery": "uri",
            "resolution": resolution,
            "aspect_ratio": ratio,
            "duration": _clamp_google_duration(duration),
        },
    }

    url = f"{settings.gemini_base_url}/v1beta/interactions"
    req_timeout = max(settings.VIDEO_TIMEOUT, 300.0)
    try:
        async with _make_client(timeout=req_timeout) as http:
            resp = await http.post(url, headers=_google_headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:360] if exc.response is not None else ""
        if settings.gemini_api_key:
            body = body.replace(settings.gemini_api_key, "[REDACTED]")
        raise VideoGenError(
            f"Google Gemini 视频提交失败 ({exc.response.status_code}): {body}"
        ) from exc
    except Exception as exc:
        msg = str(exc)
        if settings.gemini_api_key:
            msg = msg.replace(settings.gemini_api_key, "[REDACTED]")
        raise VideoGenError(f"Google Gemini 视频提交失败（请检查网络/VIDEO_PROXY）: {msg}") from exc

    interaction_id = str(data.get("id") or f"gm-{uuid.uuid4().hex[:8]}")
    status = str(data.get("status") or "").lower()
    deadline = time.monotonic() + settings.VIDEO_TIMEOUT

    # 如果后台异步执行，则轮询直到 completed
    if status not in {"completed", "succeeded"}:
        poll_url = f"{settings.gemini_base_url}/v1beta/interactions/{interaction_id}"
        attempt = 0
        while time.monotonic() < deadline:
            if status in {"failed", "cancelled", "error"}:
                detail = data.get("errors") or data.get("error") or data
                raise VideoGenError(f"Google Gemini 生成失败: {str(detail)[:300]}")
            await asyncio.sleep(settings.VIDEO_POLL_INTERVAL)
            attempt += 1
            try:
                async with _make_client(timeout=60.0) as http:
                    r = await http.get(poll_url, headers=_google_headers())
                    r.raise_for_status()
                    data = r.json()
            except Exception as exc:
                logger.warning("google interaction poll %s #%d warning: %s", interaction_id, attempt, exc)
                continue

            status = str(data.get("status") or "").lower()
            if status in {"completed", "succeeded"}:
                break
            if status in {"failed", "cancelled", "error"}:
                detail = data.get("errors") or data.get("error") or data
                raise VideoGenError(f"Google Gemini 生成失败: {str(detail)[:300]}")
        else:
            raise VideoGenError(
                f"Google Gemini 等待超时（{settings.VIDEO_TIMEOUT:.0f} 秒），任务 {interaction_id} 仍未完成"
            )

    b64_video, video_uri = _extract_interaction_video(data)
    dest = settings.MEDIA_DIR / f"gm-{interaction_id[:8]}-{uuid.uuid4().hex[:6]}.mp4"

    if b64_video:
        _write_base64_video(b64_video, dest)
        source_url = ""
    elif video_uri:
        download_uri = await _wait_google_file_active(video_uri, deadline)
        await _download_url(
            download_uri,
            dest,
            headers={"x-goog-api-key": settings.gemini_api_key},
        )
        source_url = video_uri
    else:
        raise VideoGenError(f"Google Gemini 返回已完成但未找到视频数据: {str(data)[:260]}")

    return {
        "taskId": interaction_id,
        "path": str(dest),
        "sourceUrl": source_url,
        "cover": "",
        "bytes": dest.stat().st_size,
        "provider": "google",
        "model": use_model,
    }


# ============================================================================
# Provider 2: Google Veo 3.1 — predictLongRunning (Vertex / 兼容网关)
# ============================================================================

async def _generate_google_veo(
    prompt: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    model: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 6.0,
) -> dict[str, Any]:
    if not settings.google_veo_configured:
        raise VideoNotConfigured(reason_unavailable("google_veo"))

    clean_prompt = (prompt or "").strip()[:MAX_PROMPT_CHARS_GOOGLE]
    if not clean_prompt and not image_bytes:
        raise VideoGenError("prompt 与 image 不能同时为空")

    use_model = (model or settings.GOOGLE_VEO_MODEL or "veo-3.1-fast-generate-001").strip()
    ratio = aspect_ratio if aspect_ratio in ("9:16", "16:9") else "9:16"
    # Veo 3.1 支持 4 / 6 / 8 秒
    veo_sec = 4 if duration <= 5 else (6 if duration <= 7 else 8)

    instance: dict[str, Any] = {"prompt": clean_prompt}
    if image_bytes:
        instance["image"] = {
            "bytesBase64Encoded": base64.b64encode(image_bytes).decode("utf-8"),
            "mimeType": mime or "image/jpeg",
        }

    payload: dict[str, Any] = {
        "instances": [instance],
        "parameters": {
            "aspectRatio": ratio,
            "durationSeconds": veo_sec,
            "resolution": settings.GEMINI_VIDEO_RESOLUTION or "720p",
        },
    }

    url = f"{settings.gemini_base_url}/v1beta/models/{use_model}:predictLongRunning"
    try:
        async with _make_client(timeout=120.0) as http:
            resp = await http.post(url, headers=_google_headers(), json=payload)
            resp.raise_for_status()
            op = resp.json()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:360] if exc.response is not None else ""
        raise VideoGenError(f"Google Veo 提交失败 ({exc.response.status_code}): {body}") from exc
    except Exception as exc:
        raise VideoGenError(f"Google Veo 提交失败: {exc}") from exc

    op_name = str(op.get("name") or "")
    if not op_name:
        raise VideoGenError(f"Google Veo 未返回 operation name: {str(op)[:200]}")

    deadline = time.monotonic() + settings.VIDEO_TIMEOUT
    poll_url = f"{settings.gemini_base_url}/v1beta/{op_name.lstrip('/')}"
    while not op.get("done"):
        if time.monotonic() >= deadline:
            raise VideoGenError(f"Google Veo 等待超时（{settings.VIDEO_TIMEOUT:.0f} 秒）")
        await asyncio.sleep(settings.VIDEO_POLL_INTERVAL)
        try:
            async with _make_client(timeout=60.0) as http:
                r = await http.get(poll_url, headers=_google_headers())
                r.raise_for_status()
                op = r.json()
        except Exception as exc:
            logger.warning("google veo poll warning: %s", exc)
            continue

    if op.get("error"):
        raise VideoGenError(f"Google Veo 生成失败: {str(op['error'])[:300]}")

    resp_obj = op.get("response") or {}
    gvr = resp_obj.get("generateVideoResponse") or resp_obj
    samples = gvr.get("generatedSamples") or resp_obj.get("videos") or []
    first = samples[0] if samples else {}
    video_obj = first.get("video") if isinstance(first, dict) and "video" in first else first
    if not isinstance(video_obj, dict):
        raise VideoGenError(f"Google Veo 响应格式异常: {str(op)[:260]}")

    task_short = op_name.split("/")[-1][:10]
    dest = settings.MEDIA_DIR / f"veo-{task_short}-{uuid.uuid4().hex[:6]}.mp4"
    b64 = video_obj.get("bytesBase64Encoded") or video_obj.get("data")
    uri = video_obj.get("uri")

    if b64:
        _write_base64_video(str(b64), dest)
        source_url = ""
    elif uri:
        dl = await _wait_google_file_active(str(uri), deadline)
        await _download_url(dl, dest, headers={"x-goog-api-key": settings.gemini_api_key})
        source_url = str(uri)
    else:
        raise VideoGenError(f"Google Veo 未返回视频地址或字节: {str(video_obj)[:240]}")

    return {
        "taskId": op_name,
        "path": str(dest),
        "sourceUrl": source_url,
        "cover": "",
        "bytes": dest.stat().st_size,
        "provider": "google_veo",
        "model": use_model,
    }


# ============================================================================
# Provider 3: 智谱 CogVideoX（保留原通道，向后兼容）
# ============================================================================

def _zhipu_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.zhipu_video_api_key}",
        "Content-Type": "application/json",
    }


ZHIPU_FLASH_RATIO_SIZES: dict[str, str] = {
    "9:16": "1080x1920",
    "16:9": "1920x1080",
    "1:1": "1024x1024",
}


async def submit(
    prompt: str,
    image_data_uri: str | None = None,
    model: str | None = None,
    size: str | None = None,
) -> str:
    """提交智谱生成任务，返回 task id。"""
    if not settings.zhipu_video_configured:
        raise VideoNotConfigured(reason_unavailable("zhipu"))

    prompt = (prompt or "").strip()
    if not prompt and not image_data_uri:
        raise VideoGenError("prompt 与 image 不能同时为空")

    use_size = (size or settings.VIDEO_SIZE or "1080x1920").strip()
    payload: dict[str, Any] = {
        "model": model or settings.VIDEO_MODEL,
        "prompt": prompt[:MAX_PROMPT_CHARS_ZHIPU],
        "size": use_size,
        "fps": settings.VIDEO_FPS,
        "quality": settings.VIDEO_QUALITY,
    }
    if image_data_uri:
        payload["image_url"] = image_data_uri

    url = f"{settings.video_base_url}/videos/generations"
    try:
        async with _make_client(timeout=120.0) as http:
            resp = await http.post(url, headers=_zhipu_headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        body = exc.response.text[:300] if exc.response is not None else ""
        if "1214" in body or "size" in body.lower():
            raise VideoGenError(
                f"分辨率 {use_size} 不被 {payload['model']} 支持。"
                "免费版 cogvideox-flash 可用：720x480 / 1024x1024 / 1280x960 / 960x1280 / "
                "1920x1080 / 1080x1920 / 2048x1080 / 3840x2160。"
                f"改 server/.env 的 VIDEO_SIZE 后重试。上游原文：{body[:120]}"
            ) from exc
        raise VideoGenError(f"智谱提交失败 {exc.response.status_code}: {body}") from exc
    except Exception as exc:
        raise VideoGenError(f"智谱提交失败: {exc}") from exc

    task_id = str(data.get("id") or "")
    if not task_id:
        raise VideoGenError(f"上游未返回任务 id: {str(data)[:200]}")
    logger.info("zhipu video task submitted: %s model=%s size=%s i2v=%s", task_id, payload["model"], use_size, bool(image_data_uri))
    return task_id


async def poll(task_id: str) -> dict[str, Any]:
    url = f"{settings.video_base_url}/async-result/{task_id}"
    async with _make_client(timeout=60.0) as http:
        resp = await http.get(url, headers=_zhipu_headers())
        resp.raise_for_status()
        return resp.json()


async def wait(task_id: str) -> dict[str, str]:
    """轮询智谱任务直到 SUCCESS / FAIL / 超时。返回 {url, cover}。"""
    deadline = time.monotonic() + settings.VIDEO_TIMEOUT
    attempt = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(settings.VIDEO_POLL_INTERVAL)
        attempt += 1
        try:
            data = await poll(task_id)
        except Exception as exc:
            logger.warning("poll %s 第 %d 次失败: %s", task_id, attempt, exc)
            continue

        status = str(data.get("task_status") or "").upper()
        if status == "SUCCESS":
            results = data.get("video_result") or []
            first = results[0] if results else {}
            if not first.get("url"):
                raise VideoGenError("任务成功但未返回视频地址")
            return {
                "url": first["url"],
                "cover": first.get("cover_image_url") or "",
            }
        if status == "FAIL":
            detail = data.get("error") or data
            raise VideoGenError(f"任务失败: {str(detail)[:300]}")

    raise VideoGenError(
        f"等待超时（{settings.VIDEO_TIMEOUT:.0f} 秒），任务 {task_id} 仍未完成"
    )


async def download(url: str, dest: Path) -> Path:
    return await _download_url(url, dest)


async def _generate_zhipu(
    prompt: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    model: str | None = None,
    aspect_ratio: str = "9:16",
) -> dict[str, Any]:
    data_uri = None
    if image_bytes:
        data_uri = f"data:{mime};base64," + base64.b64encode(image_bytes).decode()

    use_model = (model or settings.VIDEO_MODEL or "cogvideox-flash").strip()
    use_size = ZHIPU_FLASH_RATIO_SIZES.get((aspect_ratio or "").strip(), settings.VIDEO_SIZE)
    task_id = await submit(prompt, data_uri, model=use_model, size=use_size)
    result = await wait(task_id)
    dest = settings.MEDIA_DIR / f"gv-{task_id[:8]}-{uuid.uuid4().hex[:6]}.mp4"
    await download(result["url"], dest)
    return {
        "taskId": task_id,
        "path": str(dest),
        "sourceUrl": result["url"],
        "cover": result.get("cover", ""),
        "bytes": dest.stat().st_size,
        "provider": "zhipu",
        "model": use_model,
    }


# ============================================================================
# 统一调度入口
# ============================================================================

async def generate(
    prompt: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    model: str | None = None,
    provider: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 5.0,
) -> dict[str, Any]:
    """统一生成入口：按 provider 路由到 Google Gemini / Google Veo / 智谱 CogVideoX。"""
    target = resolve_provider(provider, model)
    if target == "google":
        return await _generate_google_interactions(
            prompt,
            image_bytes=image_bytes,
            mime=mime,
            model=model,
            aspect_ratio=aspect_ratio,
            duration=duration,
        )
    if target == "google_veo":
        return await _generate_google_veo(
            prompt,
            image_bytes=image_bytes,
            mime=mime,
            model=model,
            aspect_ratio=aspect_ratio,
            duration=duration,
        )
    return await _generate_zhipu(
        prompt,
        image_bytes=image_bytes,
        mime=mime,
        model=model,
        aspect_ratio=aspect_ratio,
    )
