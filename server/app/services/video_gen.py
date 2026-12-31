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
from io import BytesIO
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps

from app.config import settings

logger = logging.getLogger(__name__)

_GFLOW_VIDEO_LOCK = threading.Lock()
MAX_PROMPT_CHARS_ZHIPU = 512
MAX_PROMPT_CHARS_DASHSCOPE = 1800
MAX_PROMPT_CHARS_GOOGLE = 2000
MIN_VALID_BYTES = 1024  # 小于 1KB 视为下载失败 / 空文件

VALID_PROVIDERS = ("google_flow", "dashscope", "google", "google_veo", "zhipu")
VALID_ASPECT_RATIOS = ("9:16", "16:9", "1:1")
VALID_GOOGLE_RESOLUTIONS = ("360p", "720p", "1080p", "4k")
GOOGLE_FLOW_MODELS = (
    {"id": "omni-1.2", "label": "Google Flow · Omni 1.2 Flash（推荐 · 参考图锁实物 + 真人原生中文口播 · 3-15s）", "supportsNativeAudio": True},
    {"id": "veo-lite", "label": "Google Flow · Veo 3.1 Lite（高清质感 + 原生配音 · 4/6/8s）", "supportsNativeAudio": True},
)
DASHSCOPE_MODELS = (
    {"id": "wan2.6-i2v-flash", "label": "通义万相 2.6-I2V-Flash（极速推荐 · 约1分钟出片 · 15s多镜头+原生配音）", "supportsNativeAudio": True},
    {"id": "wan2.7-r2v", "label": "通义万相 2.7-R2V（参考大片旗舰 · 约3-6分钟慢出 · 15s多镜头+原生配音）", "supportsNativeAudio": True},
    {"id": "wan2.7-i2v", "label": "通义万相 2.7-I2V（首帧大片旗舰 · 约2-4分钟 · 15s多镜头+原生配音）", "supportsNativeAudio": True},
    {"id": "wan2.6-i2v", "label": "通义万相 2.6-I2V（高清质感 · 约2-3分钟 · 15s多镜头+原生配音）", "supportsNativeAudio": True},
    {"id": "wan2.6-r2v", "label": "通义万相 2.6-R2V（参考生视频 · 10s多镜头+原生配音）", "supportsNativeAudio": True},
    {"id": "happywan-prime", "label": "HappyWan-Prime（高速全能参考 · 15s+大片 · 需账户余额）", "supportsNativeAudio": True},
    {"id": "happywan", "label": "HappyWan（标准全能参考 · 15s+大片 · 需账户余额）", "supportsNativeAudio": True},
    {"id": "wan3.0-video", "label": "通义万相 3.0-Video（旗舰参考生视频 · 需账户余额）", "supportsNativeAudio": True},
)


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
    if m in {"omni-1.2", "omni-1.2-flash", "veo-lite", "veo-lite-lp"} or m.startswith("google-flow/"):
        return "google_flow"
    if m.startswith(("wan", "happywan")):
        return "dashscope"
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
    if provider == "google_flow":
        return settings.GFLOW_VIDEO_MODEL or "omni-1.2"
    if provider == "dashscope":
        return settings.DASHSCOPE_VIDEO_MODEL or "wan2.6-i2v-flash"
    if provider == "google":
        return settings.GEMINI_VIDEO_MODEL or "gemini-omni-1.2-flash"
    if provider == "google_veo":
        return settings.GOOGLE_VEO_MODEL or "veo-3.1-fast-generate-001"
    return settings.VIDEO_MODEL or "cogvideox-flash"


def is_provider_configured(provider: str) -> bool:
    if provider == "google_flow":
        return settings.gflow_configured
    if provider == "dashscope":
        return settings.dashscope_video_configured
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
    if p == "google_flow":
        return "未检测到本机 gflow CLI：请安装 gflow-cli 并完成 Google Flow 登录"
    if p == "dashscope":
        if not settings.DASHSCOPE_API_KEY:
            return (
                "未配置阿里云百炼/千问密钥：请在 server/.env 填写 DASHSCOPE_API_KEY"
                "（千问 AI 平台按量付费 Key），可选配 DASHSCOPE_VIDEO_MODEL 后重启"
            )
        return "阿里云百炼/千问视频模型未配置（请检查 server/.env 的 DASHSCOPE_VIDEO_MODEL）"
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
    """强模型默认支持传商品参考图以保真商品主体。"""
    p = resolve_provider(provider, model)
    m = (model or default_model(p)).lower()
    if p in {"google_flow", "dashscope", "google", "google_veo"}:
        return True
    return "cogvideox-3" in m


def supports_native_audio(provider: str, model: str | None = None) -> bool:
    """判断指定视频引擎与子模型是否支持原生人声口播/旁白与电影音效。"""
    p = resolve_provider(provider, model)
    m = (model or default_model(p)).lower()
    if p == "dashscope":
        return any(tag in m for tag in ("wan2.7", "wan2.6", "wan3", "happywan"))
    if p in {"google_flow", "google", "google_veo"}:
        return True
    return False


def recommended_concurrency(provider: str, model: str | None = None) -> int:
    """Google Flow 同一 Profile 串行执行避免锁冲突，其它通道按 VIDEO_CONCURRENCY 并发。"""
    p = resolve_provider(provider, model)
    m = (model or default_model(p)).lower()
    if p == "google_flow":
        return 1
    if p == "zhipu" and "flash" in m:
        return 1
    return max(1, min(settings.VIDEO_CONCURRENCY, 4))


def list_providers() -> list[dict[str, Any]]:
    """供前端展示的视频生成引擎：主推 Google Flow（Omni 1.2 / Veo 3.1 真人原生口播）。"""
    flow_ready = settings.gflow_configured
    return [
        {
            "id": "google_flow",
            "name": "Google Flow · Omni 1.2 / Veo 3.1（推荐 · 真人原生中文口播）" if flow_ready else "Google Flow · Omni 1.2 / Veo 3.1（未就绪）",
            "model": settings.GFLOW_VIDEO_MODEL or "omni-1.2",
            "models": list(GOOGLE_FLOW_MODELS),
            "configured": flow_ready,
            "disabled": not flow_ready,
            "endpoint": "flow.google.com (gflow CLI)",
            "resolution": "720P",
            "supportsReferenceImage": True,
            "supportsNativeAudio": True,
            "recommendedConcurrency": 1,
            "reason": "" if flow_ready else reason_unavailable("google_flow"),
            "note": "调用 Google Flow 生成 9:16 竖屏真人实测口播宣传片，支持参考图锁死商品外观与自然中文配音",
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
    enable_audio: bool = False,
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
            **({"generateAudio": True} if enable_audio else {}),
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
# Provider 0: 阿里云百炼 / 千问 AI 平台（通义万相 Wan2.6 / Wan2.2 / Wan3.0）
# ============================================================================

def _prepare_dashscope_data_uri(image_bytes: bytes, fallback_mime: str = "image/jpeg") -> str:
    """把本地参考图转 RGB + 长边<=1280 JPEG Data URI，兼容通义万相异步任务且避免透明底报错。"""
    try:
        img = Image.open(BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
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
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        return f"data:{fallback_mime or 'image/jpeg'};base64,{b64}"


def _dashscope_headers(async_mode: bool = False) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
        "Content-Type": "application/json",
    }
    if async_mode:
        headers["X-DashScope-Async"] = "enable"
    return headers


def _normalize_dashscope_resolution(raw: str | None) -> str:
    v = (raw or settings.DASHSCOPE_VIDEO_RESOLUTION or "720P").strip().upper()
    return v if v in {"480P", "720P", "1080P"} else "720P"


def _clamp_dashscope_duration(duration: float, model: str) -> int:
    m = (model or "").lower()
    try:
        sec = int(round(float(duration or 5)))
    except (TypeError, ValueError):
        sec = 5
    # wan2.7 / wan2.6-i2v* / wan3.0 均原生支持最长 15 秒商业大片；wan2.6-r2v / wan2.2 支持 5/10 秒
    if "wan2.7" in m or "wan3" in m or "happywan" in m or ("wan2.6" in m and "r2v" not in m):
        if sec >= 13:
            return 15
        if sec >= 8:
            return 10
        return 5
    return 5 if sec <= 7 else 10


def _prompt_requests_multi_shot(prompt: str) -> bool:
    p = prompt or ""
    return any(k in p for k in ("多镜头", "镜头1", "镜头 1", "第1个镜头", "分镜", "[0-", "【0-", "切至", "multi-shot"))


def _build_dashscope_payload(
    prompt: str,
    model: str,
    image_data_uri: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 5.0,
    enable_audio: bool = False,
) -> dict[str, Any]:
    """按模型世代构造百炼/千问通义万相异步任务请求体（兼容 wan2.7 / wan2.6 / wan3.0 / wan2.2）。"""
    clean_prompt = (prompt or "").strip()[:MAX_PROMPT_CHARS_DASHSCOPE]
    m = (model or "").strip().lower()
    ratio = aspect_ratio if aspect_ratio in VALID_ASPECT_RATIOS else "9:16"
    resolution = _normalize_dashscope_resolution(settings.DASHSCOPE_VIDEO_RESOLUTION)
    dur = _clamp_dashscope_duration(duration, m)

    if "wan2.7" in m:
        # Wan2.7 世代（wan2.7-r2v / wan2.7-i2v）：使用 input.media，原生支持 15s + 自然语言时间戳多镜头（不传 shot_type）
        input_obj: dict[str, Any] = {"prompt": clean_prompt}
        if image_data_uri:
            media_type = "reference_image" if "r2v" in m else "first_frame"
            input_obj["media"] = [{"type": media_type, "url": image_data_uri}]
        params_obj: dict[str, Any] = {
            "resolution": resolution,
            "duration": dur,
            "prompt_extend": True,
            "watermark": False,
        }
        if "r2v" in m:
            params_obj["ratio"] = ratio
        return {"model": model, "input": input_obj, "parameters": params_obj}

    if "happywan" in m:
        # HappyWan / HappyWan-Prime 全能多模态参考协议（支持 15s+ 与原生音画同步）
        input_obj = {"prompt": clean_prompt}
        if image_data_uri:
            input_obj["reference_images"] = [image_data_uri]
        params_obj = {
            "resolution": resolution.lower(),
            "aspect_ratio": ratio,
            "duration": dur,
            "generate_audio": bool(enable_audio),
            "watermark": False,
        }
        return {"model": model, "input": input_obj, "parameters": params_obj}

    if "wan3" in m:
        # Wan3.0 All-in-One 参考生视频协议
        input_obj = {"prompt": clean_prompt}
        if image_data_uri:
            input_obj["media"] = [{"type": "image", "url": image_data_uri}]
        params_obj = {
            "resolution": resolution,
            "aspect_ratio": ratio,
            "duration": dur,
            "generate_audio": bool(enable_audio),
        }
        return {"model": model, "input": input_obj, "parameters": params_obj}

    # Wan2.6 / Wan2.2 图生视频或参考生视频协议
    input_obj = {"prompt": clean_prompt}
    params_obj = {
        "resolution": resolution,
        "duration": dur,
        "prompt_extend": True,
        "watermark": False,
    }
    if image_data_uri:
        if "r2v" in m:
            input_obj["reference_urls"] = [image_data_uri]
        else:
            input_obj["img_url"] = image_data_uri
    elif "i2v" not in m:
        params_obj["size"] = "720*1280" if ratio == "9:16" else ("1080*1080" if ratio == "1:1" else "1280*720")
    if "wan2.6" in m:
        # 原生口播开关 + 多镜头商业大片自动开启 shot_type=multi（需配合 prompt_extend=true）
        params_obj["audio"] = bool(enable_audio)
        if dur >= 10 or _prompt_requests_multi_shot(clean_prompt):
            params_obj["shot_type"] = "multi"
        if "r2v" in m:
            params_obj["size"] = "720*1280" if ratio == "9:16" else ("1080*1080" if ratio == "1:1" else "1280*720")
    return {"model": model, "input": input_obj, "parameters": params_obj}


def _extract_dashscope_video_url(data: dict[str, Any]) -> str:
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    url = str(output.get("video_url") or output.get("videoUrl") or "").strip()
    if url:
        return url
    results = output.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict):
                cand = str(item.get("url") or item.get("video_url") or "").strip()
                if cand:
                    return cand
    return ""


async def _generate_dashscope(
    prompt: str,
    image_bytes: bytes | None = None,
    mime: str = "image/jpeg",
    model: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 5.0,
    enable_audio: bool = False,
    on_progress: Any = None,
) -> dict[str, Any]:
    """调用阿里云百炼 / 千问 AI 平台通义万相异步视频生成接口。"""
    if not settings.dashscope_video_configured:
        raise VideoNotConfigured(reason_unavailable("dashscope"))

    use_model = (model or settings.DASHSCOPE_VIDEO_MODEL or "wan2.6-i2v-flash").strip()
    data_uri = _prepare_dashscope_data_uri(image_bytes, mime) if image_bytes else None
    payload = _build_dashscope_payload(
        prompt,
        model=use_model,
        image_data_uri=data_uri,
        aspect_ratio=aspect_ratio,
        duration=duration,
        enable_audio=enable_audio,
    )
    submit_url = f"{settings.dashscope_base_url}/services/aigc/video-generation/video-synthesis"

    async with _make_client(timeout=60.0) as http:
        resp = await http.post(submit_url, headers=_dashscope_headers(async_mode=True), json=payload)
        if resp.status_code >= 400:
            raise VideoGenError(
                f"阿里云通义万相提交失败 HTTP {resp.status_code}: {resp.text[:320]}"
            )
        submit_data = resp.json()

    output = submit_data.get("output") if isinstance(submit_data.get("output"), dict) else {}
    task_id = str(output.get("task_id") or submit_data.get("task_id") or "").strip()
    if not task_id:
        raise VideoGenError(f"阿里云通义万相未返回 task_id: {str(submit_data)[:300]}")

    poll_url = f"{settings.dashscope_base_url}/tasks/{task_id}"
    # 10-15s 长视频或 wan2.7 / happywan 旗舰模型云端排队+渲染可能需 3-8 分钟，放宽超时至 600s 防中途掐断白花钱
    is_heavy = float(duration or 5.0) >= 10.0 or any(k in use_model.lower() for k in ("wan2.7", "happywan", "wan3"))
    timeout_sec = max(settings.VIDEO_TIMEOUT, 600.0 if is_heavy else 300.0)
    t_start = time.monotonic()
    deadline = t_start + timeout_sec
    interval = max(3.0, min(settings.VIDEO_POLL_INTERVAL, 10.0))
    poll_data: dict[str, Any] = {}

    async with _make_client(timeout=60.0) as http:
        while True:
            resp = await http.get(poll_url, headers=_dashscope_headers(async_mode=False))
            if resp.status_code >= 400:
                raise VideoGenError(
                    f"阿里云通义万相轮询失败 HTTP {resp.status_code}: {resp.text[:300]}"
                )
            poll_data = resp.json()
            out = poll_data.get("output") if isinstance(poll_data.get("output"), dict) else {}
            status = str(out.get("task_status") or "").upper()
            if callable(on_progress):
                try:
                    on_progress(status or "PENDING", time.monotonic() - t_start, task_id)
                except Exception:  # noqa: BLE001
                    pass
            if status == "SUCCEEDED":
                break
            if status in {"FAILED", "CANCELED", "CANCELLED", "UNKNOWN"}:
                err_msg = out.get("message") or out.get("code") or poll_data.get("message") or status
                raise VideoGenError(f"阿里云通义万相生成失败（{status}）：{str(err_msg)[:280]}")
            if time.monotonic() > deadline:
                raise VideoGenError(
                    f"阿里云通义万相任务 {task_id} 超过 {int(timeout_sec)}s 仍为 {status or 'PENDING'}"
                )
            await asyncio.sleep(interval)

    video_url = _extract_dashscope_video_url(poll_data)
    if not video_url:
        raise VideoGenError(f"阿里云通义万相任务成功但未返回 video_url: {str(poll_data)[:300]}")

    dest = settings.MEDIA_DIR / f"gv-ds-{task_id[:8]}-{uuid.uuid4().hex[:6]}.mp4"
    await _download_url(video_url, dest)
    return {
        "taskId": task_id,
        "path": str(dest),
        "sourceUrl": video_url,
        "cover": "",
        "bytes": dest.stat().st_size,
        "provider": "dashscope",
        "model": use_model,
    }


# ============================================================================
# Provider 0: Google Flow CLI (Omni 1.2 / Veo 3.1)
# ============================================================================

def _run_gflow_video_sync(
    prompt: str,
    image_bytes: bytes | None,
    use_model: str,
    aspect_ratio: str,
    duration: float,
) -> dict[str, Any]:
    if not settings.gflow_configured:
        raise VideoNotConfigured(reason_unavailable("google_flow"))
    clean_model = use_model.replace("google-flow/", "").strip() or "omni-1.2"
    if clean_model not in {"omni-1.2", "omni-1.2-flash", "veo-lite", "veo-lite-lp"}:
        clean_model = "omni-1.2"
    ratio = aspect_ratio if aspect_ratio in {"9:16", "16:9"} else "9:16"
    dur = int(round(duration or 8.0))
    if clean_model.startswith("veo-"):
        dur = 8 if dur >= 7 else (6 if dur >= 5 else 4)
    else:
        dur = max(3, min(15, dur))

    with _GFLOW_VIDEO_LOCK, tempfile.TemporaryDirectory(prefix="gflow_vid_") as tmp:
        tmp_dir = Path(tmp)
        out_dir = tmp_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [settings.GFLOW_BIN or "gflow", "video", "generate", prompt]
        if image_bytes:
            ref_file = tmp_dir / "ref.jpg"
            ref_file.write_bytes(image_bytes)
            cmd.extend(["--ref", str(ref_file)])
        cmd.extend([
            "--model", clean_model,
            "--aspect", ratio,
            "--duration", str(dur),
            "--max-credits", "60",
            "--out-dir", str(out_dir),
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
            timeout=480,
            env=env,
        )
        cands = [
            p for p in out_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in {".mp4", ".webm", ".mov"} and p.stat().st_size > MIN_VALID_BYTES
        ]
        if proc.returncode != 0 or not cands:
            raise VideoGenError(
                f"Google Flow 视频生成失败 (rc={proc.returncode}): {(proc.stderr or proc.stdout)[-320:]}"
            )
        cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        task_id = f"gflow-{uuid.uuid4().hex[:10]}"
        dest = settings.MEDIA_DIR / f"{task_id}.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cands[0], dest)
        _validate_video_file(dest)
        return {
            "taskId": task_id,
            "path": str(dest),
            "sourceUrl": "",
            "cover": "",
            "bytes": dest.stat().st_size,
            "provider": "google_flow",
            "model": f"google-flow/{clean_model}",
        }


async def _generate_google_flow(
    prompt: str,
    image_bytes: bytes | None = None,
    model: str | None = None,
    aspect_ratio: str = "9:16",
    duration: float = 8.0,
) -> dict[str, Any]:
    use_model = (model or settings.GFLOW_VIDEO_MODEL or "omni-1.2").strip()
    return await asyncio.to_thread(
        _run_gflow_video_sync, prompt, image_bytes, use_model, aspect_ratio, duration
    )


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
    enable_audio: bool = False,
    on_progress: Any = None,
) -> dict[str, Any]:
    """统一生成入口：按 provider 路由到 Google Flow / 阿里云通义万相 / Google Gemini / Google Veo / 智谱。"""
    target = resolve_provider(provider, model)
    if target == "google_flow":
        return await _generate_google_flow(
            prompt,
            image_bytes=image_bytes,
            model=model,
            aspect_ratio=aspect_ratio,
            duration=duration,
        )
    if target == "dashscope":
        return await _generate_dashscope(
            prompt,
            image_bytes=image_bytes,
            mime=mime,
            model=model,
            aspect_ratio=aspect_ratio,
            duration=duration,
            enable_audio=enable_audio,
            on_progress=on_progress,
        )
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
            enable_audio=enable_audio,
        )
    return await _generate_zhipu(
        prompt,
        image_bytes=image_bytes,
        mime=mime,
        model=model,
        aspect_ratio=aspect_ratio,
    )
