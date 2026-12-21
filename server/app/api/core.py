"""API 公共件：统一响应包 / 错误 / 分页。"""
from __future__ import annotations

from typing import Any

from fastapi import Request


def ok(data: Any, request: Request) -> dict:
    return {
        "code": 0,
        "message": "ok",
        "data": data,
        "requestId": getattr(request.state, "request_id", ""),
    }


def page(items: list, total: int, page_no: int, size: int) -> dict:
    return {"items": items, "total": total, "page": page_no, "size": size}


class ApiError(Exception):
    def __init__(self, message: str, code: int = 40001, status: int = 400):
        self.message = message
        self.code = code
        self.status = status
        super().__init__(message)
