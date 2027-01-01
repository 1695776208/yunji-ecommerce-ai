"""统一对象存储适配层（Local / 阿里云 OSS / S3 兼容对象存储：七牛云 Kodo · MinIO）。

核心设计：
- 零外部重依赖：纯标准库同时支持阿里云 OSS 虚拟主机签名（OSS V1 PUT / 预签名 URL）与通用 AWS SigV4；
- 客户端可预签名直传 OSS，服务端上传与历史媒体迁移也可直接写入 OSS，彻底绕过 2C2G 业务机带宽；
- `STORAGE_BACKEND=local` 默认落盘 `server/data/uploads`，切 `s3`/`oss` 自动生成公网 OSS/CDN 链接；
- 严格校验扩展名白名单与单文件大小上限，防恶意大文件/越权路径覆盖。
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import mimetypes
import urllib.parse
import urllib.request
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


def _is_aliyun_oss(endpoint: str) -> bool:
    return "aliyuncs.com" in (endpoint or "").lower()


def _aliyun_bucket_host(endpoint: str, bucket: str) -> tuple[str, str]:
    ep = (endpoint or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(ep if "://" in ep else f"https://{ep}")
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc or parsed.path
    if netloc.lower().startswith(f"{bucket.lower()}."):
        return scheme, netloc
    return scheme, f"{bucket}.{netloc}"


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


def put_object(
    object_key: str,
    raw: bytes,
    *,
    content_type: str = "",
    timeout: int = 45,
) -> str:
    """将字节内容上传到当前配置的存储后端（阿里云 OSS / 本地磁盘），返回可公网访问 URL。"""
    clean_key = object_key.lstrip("/")
    if not content_type:
        guessed, _ = mimetypes.guess_type(clean_key)
        content_type = guessed or "application/octet-stream"

    if backend_name() == "s3_oss":
        endpoint = getattr(settings, "OSS_ENDPOINT", "").rstrip("/")
        bucket = getattr(settings, "OSS_BUCKET", "yunji-media")
        access_key = getattr(settings, "OSS_ACCESS_KEY", "")
        secret_key = getattr(settings, "OSS_SECRET_KEY", "")

        if _is_aliyun_oss(endpoint):
            scheme, host = _aliyun_bucket_host(endpoint, bucket)
            date_str = dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
            canonical_resource = f"/{bucket}/{clean_key}"
            string_to_sign = f"PUT\n\n{content_type}\n{date_str}\n{canonical_resource}"
            sig = base64.b64encode(
                hmac.new(secret_key.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
            ).decode("utf-8")
            url = f"{scheme}://{host}/{urllib.parse.quote(clean_key, safe='/')}"
            req = urllib.request.Request(
                url,
                data=raw,
                method="PUT",
                headers={
                    "Date": date_str,
                    "Content-Type": content_type,
                    "Authorization": f"OSS {access_key}:{sig}",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status not in (200, 201, 204):
                    raise RuntimeError(f"OSS PUT failed with HTTP {resp.status}")
            pub_base = (getattr(settings, "OSS_PUBLIC_BASE_URL", "") or f"{scheme}://{host}").rstrip("/")
            return f"{pub_base}/{clean_key}"

        # Generic S3-compatible presigned PUT fallback
        presigned = generate_presigned_put(
            filename=Path(clean_key).name,
            content_type=content_type,
            prefix=str(Path(clean_key).parent).replace("\\", "/"),
        )
        req = urllib.request.Request(
            presigned["uploadUrl"],
            data=raw,
            method="PUT",
            headers={"Content-Type": content_type},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status not in (200, 201, 204):
                raise RuntimeError(f"S3 PUT failed with HTTP {resp.status}")
        return presigned["publicUrl"]

    save_local_object(clean_key, raw)
    return f"/uploads/{clean_key}"


def generate_presigned_put(
    *,
    filename: str,
    content_type: str = "application/octet-stream",
    prefix: str = "uploads",
    expires_seconds: int = 600,
) -> dict[str, Any]:
    """签发临时预签名直传地址（阿里云 OSS / S3 返回真实预签名 URL；本地模式返回签名令牌直传端点）。"""
    obj_key = make_object_key(filename, prefix=prefix)
    expires = max(60, min(int(expires_seconds or 600), 3600))
    now = dt.datetime.now(dt.timezone.utc)

    if backend_name() == "s3_oss":
        endpoint = getattr(settings, "OSS_ENDPOINT", "").rstrip("/")
        bucket = getattr(settings, "OSS_BUCKET", "yunji-media")
        region = getattr(settings, "OSS_REGION", "cn-beijing")
        access_key = getattr(settings, "OSS_ACCESS_KEY", "")
        secret_key = getattr(settings, "OSS_SECRET_KEY", "")

        if _is_aliyun_oss(endpoint):
            scheme, host = _aliyun_bucket_host(endpoint, bucket)
            exp_ts = int(now.timestamp()) + expires
            canonical_resource = f"/{bucket}/{obj_key}"
            string_to_sign = f"PUT\n\n{content_type}\n{exp_ts}\n{canonical_resource}"
            sig = base64.b64encode(
                hmac.new(secret_key.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
            ).decode("utf-8")
            qs = urllib.parse.urlencode(
                {
                    "OSSAccessKeyId": access_key,
                    "Expires": str(exp_ts),
                    "Signature": sig,
                }
            )
            upload_url = f"{scheme}://{host}/{urllib.parse.quote(obj_key, safe='/')}?{qs}"
            pub_base = (getattr(settings, "OSS_PUBLIC_BASE_URL", "") or f"{scheme}://{host}").rstrip("/")
            return {
                "backend": "s3_oss",
                "provider": "aliyun_oss",
                "method": "PUT",
                "objectKey": obj_key,
                "uploadUrl": upload_url,
                "publicUrl": f"{pub_base}/{obj_key}",
                "expiresIn": expires,
                "maxBytes": settings.MAX_UPLOAD_MB * 1024 * 1024,
                "headers": {"Content-Type": content_type},
            }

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
            "provider": "s3_compatible",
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


def resolve_media_url(
    path_or_filename: str,
    prefix: str = "media",
    *,
    inline_web: bool = False,
) -> str:
    """将数据库中的裸文件名或相对路径统一解析为当前存储后端可公网访问 URL（OSS 或本地路径）。

    当 `inline_web=True` 时，若 OSS 公网域名仍为阿里云默认 `*.aliyuncs.com`（会强制附带
    `Content-Disposition: attachment` 导致微信内置浏览器等 WebView 无法直接播放 `<video>`），
    且本地 `/media` 存在该文件，则优先返回同源 `/media/<filename>` 以支持 206 在线流式播放。
    """
    raw = (path_or_filename or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    clean = raw.lstrip("/")
    pfx = prefix.strip("/")
    if clean.startswith(f"{pfx}/"):
        rel = clean[len(pfx) + 1 :]
    else:
        rel = clean
    if backend_name() == "s3_oss":
        pub_base = (getattr(settings, "OSS_PUBLIC_BASE_URL", "") or "").rstrip("/")
        if pub_base:
            if (
                inline_web
                and pfx == "media"
                and "aliyuncs.com" in pub_base.lower()
                and (settings.MEDIA_DIR / rel).exists()
            ):
                return f"/{pfx}/{rel}"
            return f"{pub_base}/{pfx}/{rel}"
    return f"/{pfx}/{rel}"
