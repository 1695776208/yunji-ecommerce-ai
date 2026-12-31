"""统一对象存储适配层（Local / S3 兼容 OSS：阿里云 OSS · 七牛云 Kodo · MinIO）。

核心设计：
- 零外部重依赖：纯标准库实现 AWS SigV4 预签名 URL，客户端可直传 OSS 绕过 2C2G 业务机 5M 带宽；
- `STORAGE_BACKEND=local` 默认落盘 `server/data/uploads`，切 `s3` 自动生成公网 OSS/CDN 链接；
- 严格校验扩展名白名单与单文件大小上限，防恶意大文件/越权路径覆盖。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from app.config import settings

ALLOWED_MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm", ".pdf", ".docx", ".xlsx",
}


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_key(secret: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def backend_name() -> str:
    mode = (getattr(settings, "STORAGE_BACKEND", "local") or "local").strip().lower()
    if mode in {"s3", "oss", "qiniu", "minio"} and getattr(settings, "OSS_ENDPOINT", "") and getattr(settings, "OSS_ACCESS_KEY", ""):
        return "s3_oss"
    return "local"


def storage_status() -> dict[str, Any]:
    active = backend_name()
    return {
        "backend": active,
        "configuredBackend": getattr(settings, "STORAGE_BACKEND", "local"),
        "bucket": getattr(settings, "OSS_BUCKET", "") if active == "s3_oss" else "local-disk",
        "publicBaseUrl": getattr(settings, "OSS_PUBLIC_BASE_URL", "") or "/uploads",
        "presignSupported": True,
        "maxUploadMb": settings.MAX_UPLOAD_MB,
    }


def make_object_key(filename: str, prefix: str = "media") -> str:
    ext = Path(filename or "file.bin").suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in ALLOWED_MEDIA_EXTS:
        raise ValueError(f"不支持的文件后缀：{ext or '无后缀'}")
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y/%m/%d")
    safe_prefix = "".join(c for c in prefix if c.isalnum() or c in "-_").strip("-_") or "media"
    return f"{safe_prefix}/{day}/{uuid.uuid4().hex[:16]}{ext}"


def generate_presigned_put(
    *,
    filename: str,
    content_type: str = "application/octet-stream",
    prefix: str = "uploads",
    expires_seconds: int = 600,
) -> dict[str, Any]:
    """签发临时预签名直传地址（S3/OSS 返回真实 SigV4 预签名 URL；本地模式返回签名令牌直传端点）。"""
    obj_key = make_object_key(filename, prefix=prefix)
    expires = max(60, min(int(expires_seconds or 600), 3600))
    now = dt.datetime.now(dt.timezone.utc)

    if backend_name() == "s3_oss":
        endpoint = getattr(settings, "OSS_ENDPOINT", "").rstrip("/")
        bucket = getattr(settings, "OSS_BUCKET", "yunji-media")
        region = getattr(settings, "OSS_REGION", "cn-shanghai")
        access_key = getattr(settings, "OSS_ACCESS_KEY", "")
        secret_key = getattr(settings, "OSS_SECRET_KEY", "")

        parsed = urllib.parse.urlparse(endpoint)
        host = parsed.netloc or parsed.path
        scheme = parsed.scheme or "https"
        canonical_uri = f"/{bucket}/{obj_key}"

        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        credential_scope = f"{date_stamp}/{region}/s3/aws4_request"

        query_params = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{access_key}/{credential_scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": "host",
        }
        canonical_qs = "&".join(
            f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='')}"
            for k, v in sorted(query_params.items())
        )
        canonical_headers = f"host:{host}\n"
        canonical_request = "\n".join(
            ["PUT", canonical_uri, canonical_qs, canonical_headers, "host", "UNSIGNED-PAYLOAD"]
        )
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _sigv4_key(secret_key, date_stamp, region, "s3")
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        upload_url = f"{scheme}://{host}{canonical_uri}?{canonical_qs}&X-Amz-Signature={signature}"
        pub_base = (getattr(settings, "OSS_PUBLIC_BASE_URL", "") or f"{scheme}://{host}/{bucket}").rstrip("/")
        return {
            "backend": "s3_oss",
            "method": "PUT",
            "objectKey": obj_key,
            "uploadUrl": upload_url,
            "publicUrl": f"{pub_base}/{obj_key}",
            "expiresIn": expires,
            "maxBytes": settings.MAX_UPLOAD_MB * 1024 * 1024,
            "headers": {"Content-Type": content_type},
        }

    # Local signed token mode (same client contract: PUT -> publicUrl, zero code branching in frontend)
    exp_ts = int(now.timestamp()) + expires
    secret = (getattr(settings, "INTERNAL_SERVICE_SECRET", "") or "yunji-local-presign-2026").encode("utf-8")
    sig = hmac.new(secret, f"{obj_key}:{exp_ts}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return {
        "backend": "local",
        "method": "PUT",
        "objectKey": obj_key,
        "uploadUrl": f"/api/uploads/direct?key={urllib.parse.quote(obj_key, safe='')}&exp={exp_ts}&sig={sig}",
        "publicUrl": f"/uploads/{obj_key}",
        "expiresIn": expires,
        "maxBytes": settings.MAX_UPLOAD_MB * 1024 * 1024,
        "headers": {"Content-Type": content_type},
    }


def verify_local_presign(object_key: str, exp_ts: int, sig: str) -> bool:
    if not object_key or ".." in object_key or object_key.startswith("/"):
        return False
    if int(dt.datetime.now(dt.timezone.utc).timestamp()) > int(exp_ts):
        return False
    secret = (getattr(settings, "INTERNAL_SERVICE_SECRET", "") or "yunji-local-presign-2026").encode("utf-8")
    expected = hmac.new(secret, f"{object_key}:{exp_ts}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(expected, sig or "")


def save_local_object(object_key: str, raw: bytes) -> Path:
    target = (settings.UPLOAD_DIR / object_key).resolve()
    upload_root = settings.UPLOAD_DIR.resolve()
    if upload_root not in target.parents:
        raise ValueError("非法存储路径")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    return target
