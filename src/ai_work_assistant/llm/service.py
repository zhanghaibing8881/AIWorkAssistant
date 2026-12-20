"""LLM 编排：解析调用链、容错兜底、稳健 JSON 解析。"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from .client import LLMError, LLMReject, LLMTimeout, chat
from .store import chain, to_public

__all__ = ["LLMError", "LLMReject", "LLMTimeout", "complete", "complete_json", "extract_json"]

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def extract_json(text: str) -> Any:
    """从模型输出里稳健地取出 JSON。"""

    raw = (text or "").strip()
    if not raw:
        raise ValueError("模型返回为空")
    candidates: list[str] = []
    fence = _FENCE_RE.search(raw)
    if fence:
        candidates.append(fence.group(1).strip())
    candidates.append(raw)
    for opener, closer in (("{", "}"), ("[", "]")):
        start = raw.find(opener)
        end = raw.rfind(closer)
        if start != -1 and end > start:
            candidates.append(raw[start : end + 1])
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            try:
                return json.loads(candidate.replace("\u201c", '"').replace("\u201d", '"'))
            except json.JSONDecodeError:
                continue
    raise ValueError(f"无法从模型输出解析 JSON：{raw[:240]}")


async def complete(
    session: Session,
    messages: list[dict[str, str]],
    *,
    provider_id: Optional[int] = None,
    json_mode: bool = False,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> tuple[str, dict[str, Any]]:
    """沿调用链依次尝试；前一家失败（非密钥类问题优先重试一次）再落兜底。"""

    providers = chain(session, provider_id)
    if not providers:
        raise LLMError("尚未配置任何可用的 LLM provider，请到「LLM 设置」添加")

    errors: list[str] = []
    for row in providers:
        for attempt in range(2):
            try:
                text, meta = await chat(
                    row, messages, json_mode=json_mode, temperature=temperature, max_tokens=max_tokens
                )
                return text, {
                    "provider": meta.provider,
                    "model": meta.model,
                    "seconds": meta.seconds,
                    "usage": meta.usage,
                    "attempts": attempt + 1,
                    "chain": [to_public(p)["name"] for p in providers],
                }
            except LLMReject as exc:
                # 密钥/模型名这类问题换下一家更有意义，重试没价值
                errors.append(f"{row.name}: {exc}")
                break
            except (LLMTimeout, LLMError) as exc:
                errors.append(f"{row.name}#{attempt + 1}: {exc}")
                if attempt == 1:
                    break
    raise LLMError("所有 LLM provider 均失败 -> " + " | ".join(errors[-4:]))


async def complete_json(
    session: Session,
    *,
    system: str,
    user: str,
    provider_id: Optional[int] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
) -> tuple[Any, dict[str, Any]]:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    text, meta = await complete(
        session, messages, provider_id=provider_id, json_mode=True,
        temperature=temperature, max_tokens=max_tokens,
    )
    try:
        data = extract_json(text)
    except ValueError as exc:
        # 第一次没拿到合法 JSON：要求「只输出 JSON」再试一次，比直接报错省一次人工
        retry = messages + [
            {"role": "assistant", "content": text[:4000]},
            {"role": "user", "content": "上述内容不是合法 JSON。请修正语法后重新仅输出完整 JSON，不要任何解释文字。"},
        ]
        text2, meta2 = await complete(
            session, retry, provider_id=provider_id, json_mode=True,
            temperature=temperature, max_tokens=max_tokens,
        )
        data = extract_json(text2)
        meta = {**meta2, "repaired": True}
        del exc
    if not isinstance(data, (dict, list)):
        raise LLMError(f"模型返回的 JSON 顶层类型不符合预期：{type(data).__name__}")
    return data, meta
