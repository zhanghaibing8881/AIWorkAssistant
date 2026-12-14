"""LLM provider 配置存取（界面可维护，密钥不出前端明文）。"""

from __future__ import annotations

import os
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..db.models import LlmProvider, utcnow


def mask(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:3]}***{secret[-4:]}"


def resolve_api_key(row: LlmProvider) -> str:
    """显式配置的密钥优先，否则读环境变量（仓库里不出现明文密钥）。"""

    if row.api_key:
        return row.api_key
    if row.api_key_env:
        return os.environ.get(row.api_key_env, "") or os.environ.get(row.api_key_env.lower(), "")
    return ""


def to_public(row: LlmProvider) -> dict[str, Any]:
    key = resolve_api_key(row)
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "base_url": row.base_url,
        "model": row.model,
        "temperature": row.temperature,
        "max_tokens": row.max_tokens,
        "timeout_s": row.timeout_s,
        "supports_json_mode": row.supports_json_mode,
        "extra_headers": row.extra_headers or {},
        "enabled": row.enabled,
        "is_default": row.is_default,
        "is_fallback": row.is_fallback,
        "priority": row.priority,
        "api_key_env": row.api_key_env,
        "has_key": bool(key),
        "api_key_masked": mask(key),
        "last_test_at": row.last_test_at.isoformat() if row.last_test_at else None,
        "last_test_ok": row.last_test_ok,
        "last_test_msg": row.last_test_msg,
    }


def list_providers(session: Session) -> list[LlmProvider]:
    return list(
        session.scalars(select(LlmProvider).order_by(LlmProvider.priority.asc(), LlmProvider.id.asc())).all()
    )


def get_provider(session: Session, provider_id: int) -> Optional[LlmProvider]:
    return session.get(LlmProvider, provider_id)


def _clear_flag(session: Session, column: Any, keep: Optional[int]) -> None:
    for row in session.scalars(select(LlmProvider)).all():
        if getattr(row, column) and row.id != keep:
            setattr(row, column, False)


def create_provider(session: Session, payload: dict[str, Any]) -> LlmProvider:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("name 不能为空")
    if session.scalar(select(LlmProvider).where(LlmProvider.name == name)):
        raise ValueError(f"provider 名称已存在：{name}")
    row = LlmProvider(name=name)
    _apply(row, payload)
    session.add(row)
    session.flush()
    if row.is_default:
        _clear_flag(session, "is_default", row.id)
    return row


def update_provider(session: Session, provider_id: int, payload: dict[str, Any]) -> LlmProvider:
    row = session.get(LlmProvider, provider_id)
    if row is None:
        raise KeyError(f"provider {provider_id} 不存在")
    _apply(row, payload)
    session.flush()
    if row.is_default:
        _clear_flag(session, "is_default", row.id)
    return row


def delete_provider(session: Session, provider_id: int) -> bool:
    row = session.get(LlmProvider, provider_id)
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True


def set_default(session: Session, provider_id: int) -> Optional[LlmProvider]:
    row = session.get(LlmProvider, provider_id)
    if row is None:
        return None
    row.is_default = True
    row.enabled = True
    _clear_flag(session, "is_default", row.id)
    session.flush()
    return row


_WRITABLE = {
    "name",
    "kind",
    "base_url",
    "api_key",
    "api_key_env",
    "model",
    "temperature",
    "max_tokens",
    "timeout_s",
    "supports_json_mode",
    "extra_headers",
    "enabled",
    "is_default",
    "is_fallback",
    "priority",
}


def _apply(row: LlmProvider, payload: dict[str, Any]) -> None:
    for key, value in payload.items():
        if key not in _WRITABLE or value is None:
            continue
        if key == "api_key" and isinstance(value, str) and "***" in value:
            continue  # 前端回填的是掩码，忽略以免覆盖真密钥
        setattr(row, key, value)
    row.updated_at = utcnow()


def chain(session: Session, provider_id: Optional[int] = None) -> list[LlmProvider]:
    """按优先级给出可用调用链：指定 → 默认 → 兜底。"""

    rows = [r for r in list_providers(session) if r.enabled]
    if provider_id:
        picked = [r for r in rows if r.id == provider_id]
        if not picked:
            raise ValueError(f"provider {provider_id} 不存在或已禁用")
        rest = sorted(
            [r for r in rows if r.id != provider_id and (r.is_default or r.is_fallback)],
            key=lambda r: (not r.is_default, r.priority, r.id),
        )
        return picked + rest
    rows.sort(key=lambda r: (not r.is_default, r.priority, r.id))
    return rows


def seed_providers(session: Session, cfg: AppConfig) -> None:
    if session.scalar(select(LlmProvider).limit(1)):
        return
    for item in cfg.llm.bootstrap:
        payload = item.model_dump()
        row = LlmProvider(name=item.name)
        for key, value in payload.items():
            if key in _WRITABLE and value not in (None, ""):
                setattr(row, key, value)
        if item.api_key_env:
            row.api_key_env = item.api_key_env
            row.api_key = os.environ.get(item.api_key_env, "") or ""
        if not row.base_url and row.kind == "ollama":
            row.base_url = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
        row.priority = 0 if item.is_default else 100
        session.add(row)
    session.flush()
