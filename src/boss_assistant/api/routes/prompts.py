"""提示词模板接口：查看、修改、恢复默认。

「零虚构」的规则全部写在提示词里，因此必须能在界面上审阅；
改完立即生效（渲染时从数据库读取），版本号自增方便回溯历史改写记录。
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel

from ...db.models import utcnow
from ..deps import SessionDep, fail
from ...llm.prompts import get_template, list_templates, reset_template
from ...prompts import DEFAULTS

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


def _public(row) -> dict[str, Any]:
    return {
        "id": row.id,
        "key": row.key,
        "name": row.name,
        "description": row.description,
        "system": row.system,
        "user": row.user,
        "variables": row.variables or [],
        "version": row.version,
        "editable": row.editable,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "is_default": False,
    }


@router.get("")
def items(session: SessionDep) -> dict[str, Any]:
    defaults = {d["key"]: d for d in DEFAULTS}
    rows = list_templates(session)
    out = []
    for row in rows:
        data = _public(row)
        default = defaults.get(row.key)
        if default is not None:
            data["is_default"] = (row.system or "") == default["system"] and (row.user or "") == default["user"]
        out.append(data)
    known = {r.key for r in rows}
    missing = [
        {"key": d["key"], "name": d["name"], "description": d.get("description", ""), "not_seeded": True}
        for d in DEFAULTS
        if d["key"] not in known
    ]
    return {"items": out, "not_seeded": missing}


@router.get("/{key}")
def detail(key: str, session: SessionDep) -> dict[str, Any]:
    row = get_template(session, key)
    if row is None:
        default = next((d for d in DEFAULTS if d["key"] == key), None)
        if default is None:
            raise fail(404, f"未知提示词模板：{key}")
        return {
            "key": key,
            "name": default["name"],
            "description": default.get("description", ""),
            "system": default["system"],
            "user": default["user"],
            "variables": default.get("variables", []),
            "version": default.get("version", "v1"),
            "editable": True,
            "is_default": True,
            "not_seeded": True,
        }
    data = _public(row)
    default = next((d for d in DEFAULTS if d["key"] == key), None)
    if default is not None:
        data["is_default"] = (row.system or "") == default["system"] and (row.user or "") == default["user"]
    return data


class PromptPatch(BaseModel):
    system: Optional[str] = None
    user: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None


def _bump(version: str) -> str:
    text = version or "v1"
    if text.startswith("v") and text[1:].isdigit():
        return f"v{int(text[1:]) + 1}"
    return f"{text}+1"


@router.put("/{key}")
def edit(key: str, req: PromptPatch, session: SessionDep) -> dict[str, Any]:
    row = get_template(session, key)
    if row is None:
        raise fail(404, f"模板尚未初始化，请先运行初始化：{key}")
    if not row.editable:
        raise fail(403, "该模板不允许修改")
    changed = False
    for field in ("system", "user", "name", "description"):
        value = getattr(req, field)
        if value is not None and value != getattr(row, field):
            setattr(row, field, value)
            changed = True
    if changed:
        row.version = _bump(row.version)
        row.updated_at = utcnow()
        session.commit()
    return _public(row)


@router.post("/{key}/reset")
def restore(key: str, session: SessionDep) -> dict[str, Any]:
    if not reset_template(session, key):
        raise fail(404, f"没有可恢复的默认版本：{key}")
    session.commit()
    row = get_template(session, key)
    return _public(row)
