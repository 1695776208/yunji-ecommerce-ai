"""统一 LLM 模型网关（Model Layer）：基于 LangChain `ChatOpenAI` + 韧性治理。

四层解耦中的「模型层」核心职责：
1. 统一接入：用 LangChain `ChatOpenAI` 封装 OpenAI 兼容协议（DeepSeek / 通义 / 智谱 / Ollama），
   向上暴露 `get_chat_model()` / `chat()` / `chat_json()` / `chat_structured()`，换供应商只改 `.env`；
2. 提示词注入隔离：提供 `build_prompt_messages()` 基于 `ChatPromptTemplate` 分离系统指令与用户输入；
3. 高可用韧性：429 / 5xx / 超时自动指数退避 + 抖动重试；400 / 401 / 403 立即失败不盲目重试；
   内置熔断器（CLOSED / OPEN / HALF_OPEN）与主备模型自动切换（Primary → Fallback）；
4. 结构化输出强校验：`chat_structured()` 结合 Pydantic Schema 校验 + 1 次错误反馈自动纠偏；
5. 全链路可观测：每次调用自动采集 latency / tokens / model / fallback 状态并写入 `llm_trace`。

对外保持 100% 向后兼容：`LLMNotConfigured` / `LLMError` / `is_configured` / `chat` / `chat_json`。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import threading
import time
from typing import Any, AsyncIterator, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.config import settings
from app.services import llm_trace

try:
    from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
    from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
    from langchain_openai import ChatOpenAI

    LANGCHAIN_AVAILABLE = True
except Exception:  # noqa: BLE001  缺失依赖时仍可退回 httpx 直连
    AIMessage = BaseMessage = HumanMessage = SystemMessage = Any  # type: ignore[misc,assignment]
    ChatPromptTemplate = MessagesPlaceholder = ChatOpenAI = None  # type: ignore[assignment]
    LANGCHAIN_AVAILABLE = False

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
NON_RETRYABLE_STATUS_CODES = {400, 401, 403, 404, 422}


class LLMNotConfigured(RuntimeError):
    """未配置 LLM_API_KEY。"""


class LLMError(RuntimeError):
    """上游调用失败。"""


class CircuitBreaker:
    """轻量三态熔断器（CLOSED / OPEN / HALF_OPEN），防止主模型故障时每次请求都白等超时。"""

    def __init__(self, threshold: int = 3, cooldown: float = 30.0) -> None:
        self.threshold = max(1, threshold)
        self.cooldown = max(1.0, cooldown)
        self._lock = threading.Lock()
        self._state = "CLOSED"
        self._failures = 0
        self._opened_at = 0.0

    def allow_request(self) -> bool:
        with self._lock:
            if self._state == "CLOSED":
                return True
            if self._state == "OPEN":
                if time.monotonic() - self._opened_at >= self.cooldown:
                    self._state = "HALF_OPEN"
                    return True
                return False
            # HALF_OPEN：允许探针请求通过
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._state = "CLOSED"
            self._opened_at = 0.0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state == "HALF_OPEN" or self._failures >= self.threshold:
                self._state = "OPEN"
                self._opened_at = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._state = "CLOSED"
            self._failures = 0
            self._opened_at = 0.0

    def status(self) -> dict[str, Any]:
        with self._lock:
            remaining = 0.0
            if self._state == "OPEN":
                remaining = max(0.0, self.cooldown - (time.monotonic() - self._opened_at))
            return {
                "state": self._state,
                "failures": self._failures,
                "threshold": self.threshold,
                "cooldownSec": self.cooldown,
                "cooldownRemainingSec": round(remaining, 2),
            }


_PRIMARY_BREAKER = CircuitBreaker(
    threshold=settings.LLM_CIRCUIT_THRESHOLD,
    cooldown=settings.LLM_CIRCUIT_COOLDOWN,
)


def circuit_breaker_status() -> dict[str, Any]:
    return _PRIMARY_BREAKER.status()


def reset_circuit_breaker() -> None:
    _PRIMARY_BREAKER.reset()


def is_configured() -> bool:
    return settings.llm_configured


def _extract_status_code(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    resp = getattr(exc, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int):
            return sc
    return None


def _is_retryable(exc: Exception) -> bool:
    """区分瞬时故障（429/5xx/超时/断连）与确定性错误（400/401/403）。"""
    status = _extract_status_code(exc)
    if status is not None:
        if status in NON_RETRYABLE_STATUS_CODES:
            return False
        if status in RETRYABLE_STATUS_CODES:
            return True
    if isinstance(
        exc,
        (
            TimeoutError,
            asyncio.TimeoutError,
            httpx.TimeoutException,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    name = type(exc).__name__.lower()
    if any(k in name for k in ("ratelimit", "timeout", "connection", "internalserver", "serviceunavailable")):
        return True
    return False


def _to_lc_messages(messages: list[dict[str, Any]]) -> list[Any]:
    """把 OpenAI dict 风格消息转为 LangChain BaseMessage，完整兼容多模态 list content。"""
    if not LANGCHAIN_AVAILABLE:
        return messages
    converted: list[Any] = []
    for m in messages:
        if isinstance(m, BaseMessage):
            converted.append(m)
            continue
        role = (m.get("role") or "user").lower()
        content = m.get("content", "")
        if role == "system":
            converted.append(SystemMessage(content=content))
        elif role == "assistant":
            converted.append(AIMessage(content=content))
        else:
            converted.append(HumanMessage(content=content))
    return converted


def build_prompt_messages(
    system_template: str,
    user_template: str,
    variables: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """基于 LangChain `ChatPromptTemplate` 安全组装消息列表。

    把系统规则与用户变量物理隔离：用户文本里的 `{...}` 作为变量值注入，
    不会被二次解释为模板占位符，降低提示词注入与格式化异常风险。
    """
    vars_dict = dict(variables or {})
    hist_dicts = list(history or [])

    if LANGCHAIN_AVAILABLE and ChatPromptTemplate is not None:
        lc_hist = _to_lc_messages(hist_dicts)
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", system_template),
                MessagesPlaceholder(variable_name="_history", optional=True),
                ("human", user_template),
            ]
        )
        formatted = prompt.format_messages(_history=lc_hist, **vars_dict)
        out: list[dict[str, Any]] = []
        for msg in formatted:
            if isinstance(msg, SystemMessage):
                role = "system"
            elif isinstance(msg, AIMessage):
                role = "assistant"
            else:
                role = "user"
            out.append({"role": role, "content": msg.content})
        return out

    # 极简降级路径（未安装 langchain_core 时）
    sys_text = system_template.format(**vars_dict) if vars_dict else system_template
    usr_text = user_template.format(**vars_dict) if vars_dict else user_template
    return [{"role": "system", "content": sys_text}, *hist_dicts, {"role": "user", "content": usr_text}]


def get_chat_model(
    *,
    temperature: float = 0.7,
    max_tokens: int = 2048,
    json_mode: bool = False,
    timeout: float = 90.0,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> Any:
    """构造 LangChain `ChatOpenAI` 实例（供网关与 LangGraph ReAct Agent 共享）。"""
    if not LANGCHAIN_AVAILABLE or ChatOpenAI is None:
        raise LLMError("未安装 langchain-openai，无法创建 LangChain ChatModel")
    base = (base_url or settings.LLM_BASE_URL).rstrip("/")
    key = api_key or settings.LLM_API_KEY
    if not key:
        raise LLMNotConfigured(
            "未配置 LLM_API_KEY：请在 server/.env 填入 LLM_API_KEY 后重启服务"
        )
    model_kwargs: dict[str, Any] = {}
    if json_mode:
        model_kwargs["response_format"] = {"type": "json_object"}
    # max_retries=0：重试与熔断由本网关统一接管，避免 SDK 内层与网关外层双重重试放大延迟
    return ChatOpenAI(
        model=model or settings.LLM_MODEL,
        api_key=key,
        base_url=base,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        max_retries=0,
        model_kwargs=model_kwargs,
    )


def _extract_usage(ai_msg: Any) -> tuple[int, int]:
    usage = getattr(ai_msg, "usage_metadata", None)
    if isinstance(usage, dict):
        p = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        c = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        if p or c:
            return p, c
    meta = getattr(ai_msg, "response_metadata", None)
    if isinstance(meta, dict):
        tu = meta.get("token_usage") or meta.get("usage") or {}
        if isinstance(tu, dict):
            return (
                int(tu.get("prompt_tokens") or tu.get("input_tokens") or 0),
                int(tu.get("completion_tokens") or tu.get("output_tokens") or 0),
            )
    return 0, 0


async def _invoke_once(
    *,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    timeout: float,
    model: str,
    base_url: str,
    api_key: str,
) -> tuple[str, int, int]:
    """单次模型调用：优先走 LangChain ChatOpenAI，缺失依赖时自动降级 httpx。"""
    if LANGCHAIN_AVAILABLE and ChatOpenAI is not None:
        client = get_chat_model(
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            timeout=timeout,
            model=model,
            base_url=base_url,
            api_key=api_key,
        )
        ai_msg = await client.ainvoke(_to_lc_messages(messages))
        content = ai_msg.content
        if isinstance(content, list):
            parts = [
                p.get("text", "") if isinstance(p, dict) else str(p)
                for p in content
            ]
            text = "".join(parts)
        else:
            text = str(content or "")
        p_tok, c_tok = _extract_usage(ai_msg)
        return text, p_tok, c_tok

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=timeout) as http:
        resp = await http.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    usage = data.get("usage") or {}
    return (
        data["choices"][0]["message"]["content"],
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
    )


async def _call_with_retry(
    *,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    json_mode: bool,
    timeout: float,
    model: str,
    base_url: str,
    api_key: str,
    max_retries: int,
    base_delay: float,
) -> tuple[str, int, int, int]:
    """带指数退避 + 抖动的重试执行器。返回 (text, prompt_tokens, completion_tokens, attempts)。"""
    last_exc: Exception | None = None
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        try:
            text, p_tok, c_tok = await _invoke_once(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=timeout,
                model=model,
                base_url=base_url,
                api_key=api_key,
            )
            return text, p_tok, c_tok, attempts
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt >= max_retries or not _is_retryable(exc):
                break
            delay = base_delay * (2 ** attempt) + random.uniform(0.0, max(0.01, base_delay * 0.25))
            logger.warning(
                "LLM 瞬时失败 (model=%s, attempt=%d/%d): %s，%.2fs 后重试",
                model,
                attempts,
                max_retries + 1,
                exc,
                delay,
            )
            await asyncio.sleep(delay)

    assert last_exc is not None
    raise last_exc


def _wrap_llm_error(exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        body = exc.response.text[:300] if exc.response is not None else ""
        return LLMError(f"LLM 上游返回 {exc.response.status_code}: {body}")
    status = _extract_status_code(exc)
    if status is not None:
        return LLMError(f"LLM 上游返回 {status}: {str(exc)[:300]}")
    return LLMError(f"LLM 调用失败: {exc}")


async def chat(
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int = 2048,
    json_mode: bool = False,
    timeout: float = 90.0,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    *,
    scene: str = "llm_chat",
    route: str = "",
    max_retries: int | None = None,
) -> str:
    """统一异步对话入口：LangChain ChatOpenAI + 指数退避重试 + 熔断 + 主备切换 + 观测追踪。"""
    base = (base_url or settings.LLM_BASE_URL).rstrip("/")
    key = api_key or settings.LLM_API_KEY
    target_model = model or settings.LLM_MODEL
    if not key:
        raise LLMNotConfigured(
            "未配置 LLM_API_KEY：请在 server/.env 填入 LLM_API_KEY 后重启服务"
        )

    retries = settings.LLM_MAX_RETRIES if max_retries is None else max(0, int(max_retries))
    base_delay = settings.LLM_RETRY_BASE_DELAY
    is_default_channel = base_url is None and api_key is None and model is None
    can_fallback = is_default_channel and settings.llm_fallback_configured

    t0 = time.perf_counter()
    used_model = target_model
    fallback_used = False
    attempts = 0
    primary_exc: Exception | None = None

    # 1) 若主通道处于熔断打开期且配置了备用模型，直接秒切备用模型，不白等超时
    skip_primary = is_default_channel and can_fallback and not _PRIMARY_BREAKER.allow_request()
    if not skip_primary:
        try:
            text, p_tok, c_tok, attempts = await _call_with_retry(
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                timeout=timeout,
                model=target_model,
                base_url=base,
                api_key=key,
                max_retries=retries,
                base_delay=base_delay,
            )
            if is_default_channel:
                _PRIMARY_BREAKER.record_success()
            llm_trace.record_trace(
                scene=scene,
                route=route,
                model=used_model,
                fallback_used=False,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                status="ok",
                meta={"attempts": attempts, "engine": "langchain" if LANGCHAIN_AVAILABLE else "httpx"},
            )
            return text
        except Exception as exc:  # noqa: BLE001
            primary_exc = exc
            if is_default_channel and _is_retryable(exc):
                _PRIMARY_BREAKER.record_failure()
            if not can_fallback:
                llm_trace.record_trace(
                    scene=scene,
                    route=route,
                    model=used_model,
                    fallback_used=False,
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    status="error",
                    error=str(exc),
                    meta={"attempts": attempts},
                )
                raise _wrap_llm_error(exc) from exc

    # 2) 主模型熔断或失败 → 自动切换备用模型（Fallback）
    fallback_used = True
    used_model = settings.LLM_FALLBACK_MODEL
    logger.warning(
        "主模型 %s 不可用（%s），自动切换备用模型 %s",
        target_model,
        "熔断打开" if skip_primary else primary_exc,
        used_model,
    )
    try:
        text, p_tok, c_tok, fb_attempts = await _call_with_retry(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            timeout=timeout,
            model=used_model,
            base_url=settings.llm_fallback_base_url,
            api_key=settings.llm_fallback_api_key,
            max_retries=min(1, retries),
            base_delay=base_delay,
        )
        llm_trace.record_trace(
            scene=scene,
            route=route,
            model=used_model,
            fallback_used=True,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            status="degraded",
            meta={
                "primaryModel": target_model,
                "skipPrimaryByCircuit": skip_primary,
                "attempts": attempts + fb_attempts,
            },
        )
        return text
    except Exception as fb_exc:  # noqa: BLE001
        llm_trace.record_trace(
            scene=scene,
            route=route,
            model=used_model,
            fallback_used=True,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
            status="error",
            error=f"primary={primary_exc}; fallback={fb_exc}",
        )
        raise _wrap_llm_error(fb_exc) from fb_exc


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        parts = text.split("```", 2)
        if len(parts) >= 2:
            text = parts[1]
            if text.startswith("json"):
                text = text[4:]
            text = text.strip().rstrip("`").strip()
    return text


async def chat_json(
    messages: list[dict],
    temperature: float = 0.3,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    max_tokens: int = 2048,
    json_mode: bool = True,
    *,
    scene: str = "llm_json",
    route: str = "",
) -> dict:
    """要求模型返回 JSON；容错剥离 ```json 围栏。"""
    raw = await chat(
        messages,
        temperature=temperature,
        json_mode=json_mode,
        model=model,
        base_url=base_url,
        api_key=api_key,
        max_tokens=max_tokens,
        scene=scene,
        route=route,
    )
    text = _strip_json_fences(raw)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"模型返回非合法 JSON: {text[:200]}") from exc


async def chat_structured(
    messages: list[dict],
    schema: type[T],
    *,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    max_validation_retries: int = 1,
    scene: str = "llm_structured",
    route: str = "",
) -> T:
    """结构化输出强制校验（Pydantic Schema + 错误回灌自动纠偏）。

    工程实践：不盲信模型一次就吐对 JSON 字段类型。校验失败后把具体 Pydantic 报错
    回灌给模型重试一次，显著压低生产环境结构化解析失败率。
    """
    schema_hint = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    working = list(messages)
    if working and working[0].get("role") == "system":
        working[0] = {
            **working[0],
            "content": f"{working[0].get('content', '')}\n\n请严格按以下 JSON Schema 输出，不要附带额外解释：\n{schema_hint}",
        }
    else:
        working.insert(
            0,
            {
                "role": "system",
                "content": f"请严格按以下 JSON Schema 输出合法 JSON，不要附带额外解释：\n{schema_hint}",
            },
        )

    last_err: Exception | None = None
    for attempt in range(max(0, int(max_validation_retries)) + 1):
        raw = await chat(
            working,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            model=model,
            base_url=base_url,
            api_key=api_key,
            scene=scene,
            route=route,
        )
        text = _strip_json_fences(raw)
        try:
            data = json.loads(text)
            return schema.model_validate(data)
        except (json.JSONDecodeError, ValidationError) as exc:
            last_err = exc
            if attempt >= max_validation_retries:
                break
            working.append({"role": "assistant", "content": raw[:800]})
            working.append(
                {
                    "role": "user",
                    "content": (
                        f"你刚才的 JSON 未通过 Schema 校验，错误信息如下：\n{str(exc)[:600]}\n"
                        "请严格修正缺失字段或类型错误，仅重新输出合法 JSON。"
                    ),
                }
            )

    raise LLMError(f"结构化输出未通过 {schema.__name__} 校验: {last_err}") from last_err


async def chat_stream(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.5,
    max_tokens: int = 800,
    timeout: float = 60.0,
    scene: str = "llm_stream",
    route: str = "",
) -> AsyncIterator[str]:
    """OpenAI 兼容 SSE 流式补全（复用熔断器与主备模型切换，逐 Token 实时 yield 文本）。"""
    if not is_configured():
        raise LLMNotConfigured("未配置 LLM_API_KEY")

    candidates: list[tuple[str, str, str, bool]] = []
    if _PRIMARY_BREAKER.allow_request():
        candidates.append((settings.LLM_MODEL, settings.LLM_BASE_URL.rstrip("/"), settings.LLM_API_KEY, True))
    if settings.llm_fallback_configured:
        candidates.append((settings.LLM_FALLBACK_MODEL, settings.llm_fallback_base_url, settings.llm_fallback_api_key, False))
    if not candidates:
        candidates.append((settings.LLM_MODEL, settings.LLM_BASE_URL.rstrip("/"), settings.LLM_API_KEY, True))

    last_err: Exception | None = None
    for model, base_url, api_key, is_primary in candidates:
        t0 = time.perf_counter()
        emitted = False
        url = f"{base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    resp.raise_for_status()
                    async for raw_line in resp.aiter_lines():
                        line = (raw_line or "").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0].get("delta") or {}).get("content") or ""
                        if delta:
                            emitted = True
                            yield str(delta)
            if is_primary:
                _PRIMARY_BREAKER.record_success()
            llm_trace.record_trace(
                scene=scene,
                route=route or "stream",
                model=model,
                fallback_used=not is_primary,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                status="ok",
            )
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if is_primary:
                _PRIMARY_BREAKER.record_failure()
            logger.warning("llm.chat_stream failed (model=%s): %s", model, exc)
            if emitted:
                return
            continue

    raise LLMError(f"流式模型调用失败: {last_err}") from last_err
