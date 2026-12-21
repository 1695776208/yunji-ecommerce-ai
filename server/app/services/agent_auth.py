"""人工坐席鉴权：共享口令换签名令牌，坐席接口统一校验。

为什么不用完整账号体系：当前项目没有任何登录态，硬塞一张用户表会让
「客服权限」这件事牵动全局。共享口令 + 签名令牌能用最小改动真正拦住
未授权调用——没口令就拿不到令牌，没有有效令牌就不能接入/回复/移交。

令牌格式：<签发时间>.<HMAC-SHA256(secret, 时间 + ':' + 坐席名)>
- 无状态，不落库，重启后旧令牌失效（坐席重新输一次口令即可）。
- HMAC 密钥从 AGENT_PASSWORD 派生，口令改了旧令牌立即失效。
- 校验用 hmac.compare_digest 常量时间比较，防时序侧信道。

安全边界（如实说明）：
- 这是**后台坐席**的轻量门禁，不是面向公网的用户账号体系。
- 口令通过 HTTPS 传输时才安全；本机/内网演示环境可接受明文 HTTP。
- 令牌只在内存校验，服务端不记录会话，无法单独撤销某一个令牌；
  需要立即收回全部权限时，改 AGENT_PASSWORD 并重启即可。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid

from app.config import settings

TOKEN_VERSION = "v1"


def _b64encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _b64decode(text: str) -> str:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")


class AgentAuthError(Exception):
    """坐席鉴权失败，带可操作的中文提示。"""

    def __init__(self, message: str, code: int = 40301, status: int = 403):
        self.message = message
        self.code = code
        self.status = status
        super().__init__(message)


class AgentDisabled(AgentAuthError):
    def __init__(self, message: str = ""):
        super().__init__(
            message
            or "人工坐席未启用：请在 server/.env 配置 AGENT_PASSWORD 后重启后端。",
            code=50340,
            status=503,
        )


def _secret() -> bytes:
    """从口令派生 HMAC 密钥；轮门口令即废弃所有旧令牌。"""
    return hashlib.sha256(("agent:" + settings.AGENT_PASSWORD).encode("utf-8")).digest()


def _sign(issued_at: int, name: str) -> str:
    payload = f"{TOKEN_VERSION}:{issued_at}:{name}"
    return hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_password(password: str) -> bool:
    """常量时间比较，避免通过响应耗时逐字符猜口令。"""
    if not settings.agent_configured:
        raise AgentDisabled()
    if not isinstance(password, str) or not password:
        return False
    return hmac.compare_digest(password, settings.AGENT_PASSWORD)


def _issue(name: str = "") -> dict:
    """统一签发逻辑：口令登录与演示一键登录共用同一套签名令牌。"""
    issued = int(time.time())
    ttl = max(1, settings.AGENT_TOKEN_TTL_HOURS) * 3600
    agent = (name or settings.AGENT_NAME).strip()[:32] or settings.AGENT_NAME
    return {
        # 坐席名编进令牌一起签名：签发/校验必须用同一个名字，避免自相矛盾。
        "token": f"{TOKEN_VERSION}.{issued}.{_b64encode(agent)}.{_sign(issued, agent)}",
        "agent": agent,
        "expiresIn": ttl,
    }


def issue_token(password: str, name: str = "") -> dict:
    """口令换令牌。name 仅用于工作台显示，不参与权限判定。"""
    if not verify_password(password):
        raise AgentAuthError("坐席口令错误", code=40302, status=401)
    return _issue(name)


def issue_demo_token(name: str = "") -> dict:
    """演示一键登录：服务端用已配置的口令直接签发，客户端不接触口令。"""
    if not settings.agent_quick_login_enabled:
        raise AgentDisabled(
            "演示一键登录未开启：请在 server/.env 设置 AGENT_QUICK_LOGIN=true 后重启后端。"
        )
    return _issue(name)


def verify_token(token: str) -> str:
    """校验令牌，返回坐席名；无效/过期抛 AgentAuthError。"""
    if not settings.agent_configured:
        raise AgentDisabled()
    if not isinstance(token, str) or not token:
        raise AgentAuthError("缺少坐席令牌，请先在页面输入坐席口令", code=40303, status=401)
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != TOKEN_VERSION:
        raise AgentAuthError("坐席令牌格式无效，请重新输入口令", code=40303, status=401)
    try:
        issued = int(parts[1])
        agent = _b64decode(parts[2])
    except (ValueError, UnicodeDecodeError):
        raise AgentAuthError("坐席令牌格式无效，请重新输入口令", code=40303, status=401) from None

    ttl = max(1, settings.AGENT_TOKEN_TTL_HOURS) * 3600
    now = int(time.time())
    if issued > now + 60 or now - issued > ttl:
        raise AgentAuthError("坐席令牌已过期，请重新输入口令", code=40304, status=401)

    expect = _sign(issued, agent)
    if not hmac.compare_digest(parts[3], expect):
        raise AgentAuthError("坐席令牌校验失败，请重新输入口令", code=40305, status=401)
    return agent


def new_agent_id() -> str:
    return "a-" + uuid.uuid4().hex[:8]
