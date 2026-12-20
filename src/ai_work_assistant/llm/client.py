"""LLM 调用客户端：OpenAI 兼容 / Ollama / Anthropic 三种常见后端。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from .store import LlmProvider, resolve_api_key


class LLMError(RuntimeError):
    """调用失败的基类，携带可读原因供界面展示。"""

    def __init__(self, message: str, *, status: int = 0, provider: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.provider = provider


class LLMTimeout(LLMError):
    pass


class LLMReject(LLMError):
    """密钥无效、模型不存在、额度不足等需要人工处理的情况。"""


@dataclass
class ChatMeta:
    provider: str = ""
    model: str = ""
    seconds: float = 0.0
    usage: dict[str, Any] = field(default_factory=dict)


def _normalize_base(base_url: str, kind: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        if kind == "ollama":
            return "http://127.0.0.1:11434"
        raise LLMError(f"provider {kind} 未配置 base_url")
    if not base.startswith("http"):
        base = "https://" + base
    # 容忍用户把完整 endpoint 也填进 base_url
    for suffix in ("/chat/completions", "/api/chat", "/v1/messages", "/v1"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
    return base


def _endpoint(kind: str, base: str) -> str:
    if kind == "ollama":
        return f"{_normalize_base(base, kind)}/api/chat"
    if kind == "anthropic":
        return f"{_normalize_base(base, kind)}/v1/messages"
    return f"{_normalize_base(base, kind)}/chat/completions"


def _headers(provider: LlmProvider, key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if provider.kind == "anthropic":
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    headers.update(provider.extra_headers or {})
    return headers


def _build_body(provider: LlmProvider, messages: list[dict[str, str]], json_mode: bool,
                temperature: Optional[float], max_tokens: Optional[int]) -> dict[str, Any]:
    temp = provider.temperature if temperature is None else temperature
    tokens = provider.max_tokens if max_tokens is None else max_tokens
    if provider.kind == "ollama":
        body: dict[str, Any] = {
            "model": provider.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temp, "num_predict": tokens},
        }
        if json_mode and provider.supports_json_mode:
            body["format"] = "json"
        return body
    if provider.kind == "anthropic":
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        rest = [m for m in messages if m["role"] != "system"]
        return {
            "model": provider.model,
            "system": system,
            "messages": rest,
            "max_tokens": tokens,
            "temperature": temp,
        }
    body = {
        "model": provider.model,
        "messages": messages,
        "temperature": temp,
        "max_tokens": tokens,
        "stream": False,
    }
    if json_mode and provider.supports_json_mode:
        body["response_format"] = {"type": "json_object"}
    return body


def _extract(kind: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if kind == "ollama":
        return payload.get("message", {}).get("content", "") or "", payload.get("usage") and {
            "prompt_tokens": payload.get("prompt_eval_count", 0),
            "completion_tokens": payload.get("eval_count", 0),
        } or {}
    if kind == "anthropic":
        text = "".join(b.get("text", "") for b in payload.get("content", []) if b.get("type") == "text")
        usage = payload.get("usage", {}) or {}
        return text, {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
        }
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = message.get("content") or ""
    if not text and isinstance(message.get("reasoning_content"), str):
        text = message["reasoning_content"]
    if not text:
        text = choice.get("text") or ""
    return text, payload.get("usage") or {}


async def chat(
    provider: LlmProvider,
    messages: list[dict[str, str]],
    *,
    json_mode: bool = False,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> tuple[str, ChatMeta]:
    kind = (provider.kind or "openai_compat").strip()
    key = resolve_api_key(provider)
    if kind in {"openai_compat", "anthropic"} and not key:
        raise LLMReject(
            f"provider「{provider.name}」没有可用密钥"
            + (f"（环境变量 {provider.api_key_env} 未设置）" if provider.api_key_env else ""),
            provider=provider.name,
        )

    body = _build_body(provider, messages, json_mode, temperature, max_tokens)
    url = _endpoint(kind, provider.base_url)
    started = time.perf_counter()
    timeout = httpx.Timeout(provider.timeout_s or 180, connect=20)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=body, headers=_headers(provider, key))
    except httpx.TimeoutException as exc:
        raise LLMTimeout(
            f"调用超时（>{provider.timeout_s}s）：{url}", provider=provider.name
        ) from exc
    except httpx.HTTPError as exc:
        raise LLMError(f"网络错误：{exc}", provider=provider.name) from exc

    seconds = time.perf_counter() - started
    if resp.status_code >= 400:
        snippet = resp.text[:600]
        cls = LLMReject if resp.status_code in (401, 403, 404, 422) else LLMError
        raise cls(f"HTTP {resp.status_code}：{snippet}", status=resp.status_code, provider=provider.name)
    try:
        payload = resp.json()
    except ValueError as exc:
        raise LLMError(f"返回不是 JSON：{resp.text[:300]}", provider=provider.name) from exc

    text, usage = _extract(kind, payload)
    if not text.strip():
        raise LLMError("模型返回空内容", provider=provider.name)
    meta = ChatMeta(provider=provider.name, model=payload.get("model", provider.model),
                    seconds=round(seconds, 2), usage=usage)
    return text, meta


async def test_provider(provider: LlmProvider) -> tuple[bool, str, float]:
    """连通性自检：一次极短对话。"""

    messages = [
        {"role": "system", "content": "只回答两个字：正常"},
        {"role": "user", "content": "ping"},
    ]
    try:
        text, meta = await chat(provider, messages, json_mode=False, max_tokens=16, temperature=0)
    except LLMError as exc:
        return False, str(exc), 0.0
    except Exception as exc:  # pragma: no cover - 兜住意外
        return False, f"{type(exc).__name__}: {exc}", 0.0
    preview = (text or "").strip().replace("\n", " ")
    return True, f"{meta.model} · {meta.seconds}s · 返回：{preview[:60]}", meta.seconds
