"""图片上传：落盘 + 返回可直接访问的 URL。

不做自动爬取、不调第三方存储；文件存在本地 server/data/uploads，
由 main.py 挂载到 /uploads 对外提供只读访问。
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, File, Query, Request, UploadFile
from pydantic import BaseModel

from app.api.core import ApiError, ok
from app.config import settings
from app.services import storage

router = APIRouter(prefix="/uploads", tags=["上传"])


class PresignRequestIn(BaseModel):
    filename: str
    contentType: str = "image/jpeg"
    prefix: str = "uploads"
    expiresIn: int = 600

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
    mime_out = file.content_type or {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
    }.get(ext, "application/octet-stream")

    if storage.backend_name() == "s3_oss":
        obj_key = storage.make_object_key(name, prefix="uploads")
        public_url = storage.put_object(obj_key, raw, content_type=mime_out)
    else:
        target = settings.UPLOAD_DIR / name
        target.write_bytes(raw)
        public_url = f"/uploads/{name}"

    return ok(
        {
            "url": public_url,
            "filename": name,
            "originalName": file.filename or "",
            "size": len(raw),
            "contentType": mime_out,
            "format": real_format,
            "storageBackend": storage.backend_name(),
        },
        request,
    )


@router.get("/storage-status")
def get_storage_status(request: Request):
    """查询当前对象存储后端状态（local / s3_oss）与预签名能力。"""
    return ok(storage.storage_status(), request)


@router.post("/presign")
def presign_upload(payload: PresignRequestIn, request: Request):
    """签发临时预签名直传地址（S3/OSS 返回真实 SigV4 预签名 URL，绕过 2C2G 业务机 5M 带宽）。"""
    try:
        info = storage.generate_presigned_put(
            filename=payload.filename,
            content_type=payload.contentType,
            prefix=payload.prefix,
            expires_seconds=payload.expiresIn,
        )
    except ValueError as exc:
        raise ApiError(str(exc), 40013, 400) from exc
    return ok(info, request)


@router.put("/direct")
async def direct_presigned_upload(
    request: Request,
    key: str = Query(...),
    exp: int = Query(...),
    sig: str = Query(...),
):
    """本地模式下与 OSS 预签名 PUT 完全同构的直传接收端点（验签 + 限大小）。"""
    if not storage.verify_local_presign(key, exp, sig):
        raise ApiError("预签名令牌无效或已过期", 40310, 403)
    raw = await request.body()
    if not raw:
        raise ApiError("上传内容为空", 40010, 400)
    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    if len(raw) > limit:
        raise ApiError(f"文件超过 {settings.MAX_UPLOAD_MB}MB 上限", 40011, 413)
    try:
        storage.save_local_object(key, raw)
    except ValueError as exc:
        raise ApiError(str(exc), 40014, 400) from exc
    return ok({"objectKey": key, "publicUrl": f"/uploads/{key}", "size": len(raw)}, request)
