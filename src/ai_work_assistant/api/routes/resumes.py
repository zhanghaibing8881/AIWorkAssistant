"""简历接口：上传解析、手工录入、事实库确认、激活与删除。

流程约定（对应「不能胡编乱造」）：
    上传/粘贴原文 → LLM 结构化 → 用户在界面上核对事实库 → 标记 confirmed
    → 之后的每次改写都只能引用这份事实库，引用不到的内容会被拦截。
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ...config import get_config
from ...db.models import Rewrite
from ..deps import SessionDep, fail
from ...resume import (
    ParseError,
    Profile,
    active_resume,
    delete_resume,
    fact_index,
    get_resume,
    ingest_file,
    ingest_text,
    list_resumes,
    needs_confirmation,
    profile_to_text,
    resume_summary,
    save_upload,
    update_profile,
)

router = APIRouter(prefix="/api/resumes", tags=["resumes"])


def _require(session, resume_id: int):
    row = get_resume(session, resume_id)
    if row is None:
        raise fail(404, f"简历不存在：{resume_id}")
    return row


@router.get("")
def items(session: SessionDep, full: bool = False) -> dict[str, Any]:
    rows = list_resumes(session)
    return {
        "items": [resume_summary(r, include_profile=full) for r in rows],
        "active_id": next((r.id for r in rows if r.is_active), rows[0].id if rows else None),
    }


@router.get("/active")
def active(session: SessionDep) -> dict[str, Any]:
    row = active_resume(session)
    if row is None:
        return {"resume": None}
    return {"resume": resume_summary(row), "text": profile_to_text(row.profile or {})}


@router.get("/{resume_id}")
def detail(resume_id: int, session: SessionDep) -> dict[str, Any]:
    row = _require(session, resume_id)
    facts = fact_index(row.profile or {})
    rewrites = session.execute(
        select(Rewrite.id, Rewrite.job_title, Rewrite.status, Rewrite.created_at, Rewrite.markdown)
        .where(Rewrite.resume_id == row.id)
        .order_by(Rewrite.id.desc())
        .limit(50)
    ).all()
    return {
        **resume_summary(row, include_profile=True),
        "text": profile_to_text(row.profile or {}),
        "facts": [{"id": k, "text": v} for k, v in facts.items()],
        "rewrites": [
            {
                "id": r[0],
                "job_title": r[1],
                "status": r[2],
                "created_at": r[3].isoformat() if r[3] else None,
                "length": len(r[4] or ""),
            }
            for r in rewrites
        ],
    }


@router.post("/upload")
async def upload(
    session: SessionDep,
    file: UploadFile = File(...),
    name: str = Form(""),
    provider_id: Optional[int] = Form(None),
) -> dict[str, Any]:
    cfg = get_config()
    content = await file.read()
    try:
        path = save_upload(
            cfg.upload_dir,
            file.filename or "resume.txt",
            content,
            max_mb=cfg.resume.max_upload_mb,
            allowed_ext=cfg.resume.allowed_ext,
        )
    except ParseError as exc:
        raise fail(400, str(exc))
    try:
        row, meta = await ingest_file(session, path, name=name, provider_id=provider_id)
    except ParseError as exc:
        raise fail(400, str(exc))
    except Exception as exc:  # noqa: BLE001 - LLM 失败要带原文回给界面
        session.rollback()
        raise fail(502, f"简历解析失败：{exc}")
    session.commit()
    return {"resume": resume_summary(row), "meta": meta, "saved_as": str(path)}


class TextRequest(BaseModel):
    name: str = ""
    text: str = Field(..., min_length=20)
    provider_id: Optional[int] = None


@router.post("/text")
async def from_text(req: TextRequest, session: SessionDep) -> dict[str, Any]:
    try:
        row, meta = await ingest_text(session, name=req.name, text=req.text, provider_id=req.provider_id)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        raise fail(502, f"简历解析失败：{exc}")
    session.commit()
    return {"resume": resume_summary(row), "meta": meta}


class ProfilePatch(BaseModel):
    profile: dict[str, Any]
    confirmed: Optional[bool] = None


@router.patch("/{resume_id}/profile")
def patch_profile(resume_id: int, req: ProfilePatch, session: SessionDep) -> dict[str, Any]:
    """只允许改文本；条目 id 由后端保持稳定，历史审计才不会失效。"""

    row = _require(session, resume_id)
    try:
        Profile.from_raw(req.profile)
    except Exception as exc:  # noqa: BLE001 - pydantic 校验信息直接回显
        raise fail(400, f"结构化简历不符合约定：{exc}")
    updated = update_profile(session, resume_id, req.profile, confirmed=req.confirmed)
    session.commit()
    return {
        **resume_summary(updated),
        "needs_confirmation": needs_confirmation(updated.profile or {}),
    }


class ConfirmRequest(BaseModel):
    confirmed: bool = True


@router.post("/{resume_id}/confirm")
def confirm(resume_id: int, req: ConfirmRequest, session: SessionDep) -> dict[str, Any]:
    row = _require(session, resume_id)
    row.facts_confirmed = req.confirmed
    session.commit()
    return resume_summary(row)


@router.post("/{resume_id}/activate")
def activate(resume_id: int, session: SessionDep) -> dict[str, Any]:
    from ...resume import activate as _activate

    row = _activate(session, resume_id)
    if row is None:
        raise fail(404, f"简历不存在：{resume_id}")
    session.commit()
    return resume_summary(row)


@router.delete("/{resume_id}")
def remove(resume_id: int, session: SessionDep) -> dict[str, Any]:
    _require(session, resume_id)
    delete_resume(session, resume_id)
    session.commit()
    return {"deleted": resume_id}


@router.get("/{resume_id}/facts")
def facts(resume_id: int, session: SessionDep) -> dict[str, Any]:
    row = _require(session, resume_id)
    index = fact_index(row.profile or {})
    used = dict(
        session.execute(
            select(Rewrite.job_title, func.count(Rewrite.id)).where(Rewrite.resume_id == row.id).group_by(Rewrite.job_title)
        ).all()
    )
    return {"facts": [{"id": k, "text": v} for k, v in index.items()], "count": len(index), "rewrites": len(used)}


@router.post("/{resume_id}/reparse")
async def reparse(resume_id: int, session: SessionDep, provider_id: Optional[int] = None) -> dict[str, Any]:
    """用当前 LLM 配置重新结构化一次原文（原文不变，事实库覆盖重建）。"""

    row = _require(session, resume_id)
    if not (row.raw_text or "").strip():
        raise fail(400, "这条简历没有保存原文，无法重新解析")
    from ...resume import profile_from_text

    try:
        profile, meta, version = await profile_from_text(session, row.raw_text, provider_id=provider_id)
    except Exception as exc:  # noqa: BLE001
        raise fail(502, f"重新解析失败：{exc}")
    row.profile = profile.model_dump()
    row.facts_confirmed = False
    session.commit()
    return {"resume": resume_summary(row), "meta": meta, "prompt_version": version}
