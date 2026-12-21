"""图片上传：落盘 + 返回可直接访问的 URL。

不做自动爬取、不调第三方存储；文件存在本地 server/data/uploads，
由 main.py 挂载到 /uploads 对外提供只读访问。
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, File, Request, UploadFile

from app.api.core import ApiError, ok
from app.config import settings

router = APIRouter(prefix="/uploads", tags=["上传"])

# Content-Type 不可全信（部分浏览器/系统对 .jpg 报 application/octet-stream），
# 因此以「扩展名白名单 + 服务端能否解码」双重校验为准。
EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}
ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _pick_ext(filename: str, content_type: str) -> str:
    """优先按原始扩展名，其次按 MIME，最后按能否解码兜底。"""
    from pathlib import Path

    ext = Path(filename or "").suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext in ALLOWED_EXT:
        return ext
    if content_type in EXT_BY_MIME:
        return EXT_BY_MIME[content_type]
    return ""


@router.post("/image")
async def upload_image(request: Request, file: UploadFile = File(...)):
    raw = await file.read()
    if not raw:
        raise ApiError("文件为空", 40010, 400)

    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    if len(raw) > limit:
        raise ApiError(f"图片超过 {settings.MAX_UPLOAD_MB}MB 上限", 40011, 400)

    # 服务端真实解码一次：能解码才算图片，防止改后缀绕过
    from io import BytesIO

    from PIL import Image

    try:
        probe = Image.open(BytesIO(raw))
        probe.load()
        real_format = (probe.format or "").lower()
    except Exception as exc:  # noqa: BLE001
        raise ApiError(f"不是可识别的图片：{exc}"[:200], 40012, 400) from exc

    ext = _pick_ext(file.filename or "", file.content_type or "")
    if not ext:
        ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "gif": ".gif", "bmp": ".bmp"}.get(
            real_format, ".jpg"
        )

    name = f"{uuid.uuid4().hex[:16]}{ext}"
    target = settings.UPLOAD_DIR / name
    target.write_bytes(raw)

    return ok(
        {
            "url": f"/uploads/{name}",
            "filename": name,
            "originalName": file.filename or "",
            "size": len(raw),
            "contentType": file.content_type or "",
            "format": real_format,
        },
        request,
    )
