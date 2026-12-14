"""LLM provider 配置接口：增删改查、连通性测试、临时试跑。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ...db.models import utcnow
from ..deps import SessionDep, fail
from ...llm.client import test_provider
from ...llm.service import complete
from ...llm.store import (
    chain,
    create_provider,
    delete_provider,
    get_provider,
    list_providers,
    set_default,
    to_public,
    update_provider,
)

router = APIRouter(prefix="/api/llm", tags=["llm"])


class ProviderPayload(BaseModel):
    name: str = Field(default="", max_length=64)
    kind: str = "openai_compat"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    model: str = ""
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    max_tokens: Optional[int] = Field(default=None, ge=64, le=200000)
    timeout_s: Optional[int] = Field(default=None, ge=10, le=900)
    supports_json_mode: Optional[bool] = None
    extra_headers: Optional[dict[str, str]] = None
    enabled: Optional[bool] = None
    is_default: Optional[bool] = None
    is_fallback: Optional[bool] = None
    priority: Optional[int] = None


@router.get("/providers")
def providers(session: SessionDep) -> dict[str, Any]:
    rows = list_providers(session)
    return {
        "items": [to_public(r) for r in rows],
        "default": next((to_public(r)["name"] for r in rows if r.is_default), ""),
        "chain_preview": [to_public(r)["name"] for r in chain(session)],
    }


@router.get("/providers/{provider_id}")
def provider_detail(provider_id: int, session: SessionDep) -> dict[str, Any]:
    row = get_provider(session, provider_id)
    if row is None:
        raise fail(404, f"provider 不存在：{provider_id}")
    return to_public(row)


@router.post("/providers")
def add_provider(req: ProviderPayload, session: SessionDep) -> dict[str, Any]:
    try:
        row = create_provider(session, req.model_dump(exclude_none=True))
    except ValueError as exc:
        raise fail(400, str(exc))
    session.commit()
    return to_public(row)


@router.patch("/providers/{provider_id}")
def edit_provider(provider_id: int, req: ProviderPayload, session: SessionDep) -> dict[str, Any]:
    try:
        row = update_provider(session, provider_id, req.model_dump(exclude_none=True))
    except KeyError as exc:
        raise fail(404, str(exc.args[0]))
    except ValueError as exc:
        raise fail(400, str(exc))
    session.commit()
    return to_public(row)


@router.delete("/providers/{provider_id}")
def remove_provider(provider_id: int, session: SessionDep) -> dict[str, Any]:
    if not delete_provider(session, provider_id):
        raise fail(404, f"provider 不存在：{provider_id}")
    session.commit()
    return {"deleted": provider_id}


@router.post("/providers/{provider_id}/default")
def make_default(provider_id: int, session: SessionDep) -> dict[str, Any]:
    row = set_default(session, provider_id)
    if row is None:
        raise fail(404, f"provider 不存在：{provider_id}")
    session.commit()
    return to_public(row)


@router.post("/providers/{provider_id}/test")
async def run_test(provider_id: int, session: SessionDep) -> dict[str, Any]:
    row = get_provider(session, provider_id)
    if row is None:
        raise fail(404, f"provider 不存在：{provider_id}")
    ok, message, seconds = await test_provider(row)
    row.last_test_at = utcnow()
    row.last_test_ok = ok
    row.last_test_msg = message[:2000]
    session.commit()
    return {"ok": ok, "message": message, "seconds": seconds, **to_public(row)}


class AdhocRequest(BaseModel):
    provider_id: Optional[int] = None
    system: str = ""
    user: str = Field(..., min_length=1)
    json_mode: bool = False
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    max_tokens: Optional[int] = Field(default=None, ge=16, le=200000)


@router.post("/test")
async def adhoc(req: AdhocRequest, session: SessionDep) -> dict[str, Any]:
    """用当前调用链试跑一条消息，验证配置是否真的能用。"""

    messages: list[dict[str, str]] = []
    if req.system.strip():
        messages.append({"role": "system", "content": req.system})
    messages.append({"role": "user", "content": req.user})
    try:
        text, meta = await complete(
            session,
            messages,
            provider_id=req.provider_id,
            json_mode=req.json_mode,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 - 原样回给界面便于排错
        raise fail(502, f"{type(exc).__name__}: {exc}")
    return {"text": text, "meta": meta}


@router.get("/chain")
def preview_chain(session: SessionDep, provider_id: Optional[int] = None) -> dict[str, Any]:
    try:
        rows = chain(session, provider_id)
    except ValueError as exc:
        raise fail(400, str(exc))
    return {"items": [to_public(r) for r in rows]}
