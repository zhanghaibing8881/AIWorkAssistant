"""改写记录接口：发起改写、查看审计、导出交付文件。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ...config import get_config
from ...db.models import Rewrite
from ..deps import SessionDep, fail
from ...resume import (
    ExportError,
    RewriteError,
    active_resume,
    export_rewrite,
    get_resume,
    render_html,
    render_markdown,
    rewrite_resume,
)

router = APIRouter(prefix="/api/rewrites", tags=["rewrites"])


def _public(row: Rewrite, *, full: bool = False) -> dict[str, Any]:
    audit = row.audit or {}
    data = {
        "id": row.id,
        "resume_id": row.resume_id,
        "job_id": row.job_id,
        "job_title": row.job_title,
        "provider": row.provider,
        "model": row.model,
        "prompt_version": row.prompt_version,
        "status": row.status,
        "message": row.message,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "summary": {
            "blocked": len(audit.get("blocked") or []),
            "warnings": len(audit.get("warnings") or []),
            "gaps": len(audit.get("gaps") or []),
            "coverage": audit.get("coverage", 0),
            "facts_total": audit.get("facts_total", 0),
            "used_refs": len(audit.get("used_refs") or []),
        },
        "markdown_length": len(row.markdown or ""),
    }
    if full:
        data.update(
            {
                "markdown": row.markdown,
                "result": row.result or {},
                "audit": audit,
                "jd_snapshot": row.jd_snapshot,
            }
        )
    return data


def _require(session, rewrite_id: int) -> Rewrite:
    row = session.get(Rewrite, rewrite_id)
    if row is None:
        raise fail(404, f"改写记录不存在：{rewrite_id}")
    return row


class RewriteRequest(BaseModel):
    resume_id: Optional[int] = None
    job_id: Optional[int] = None
    jd_text: str = ""
    title: str = ""
    company: str = ""
    city: str = ""
    language: str = Field(default="zh", pattern="^(zh|en)$")
    length: str = Field(default="one_page", pattern="^(one_page|two_page|compact)$")
    emphasis: str = ""
    provider_id: Optional[int] = None
    deep_check: bool = True


@router.post("")
async def create(req: RewriteRequest, session: SessionDep) -> dict[str, Any]:
    resume = get_resume(session, req.resume_id) if req.resume_id else active_resume(session)
    if resume is None:
        raise fail(400, "还没有简历，请先在「简历」页上传")
    if not (resume.profile or {}).get("basic") and not resume.profile:
        raise fail(400, "简历事实库为空，请先完成结构化解析")
    try:
        row = await rewrite_resume(
            session,
            resume,
            job_id=req.job_id,
            jd_text=req.jd_text,
            title=req.title,
            company=req.company,
            city=req.city,
            language=req.language,
            length=req.length,
            emphasis=req.emphasis,
            provider_id=req.provider_id,
            deep_check_enabled=req.deep_check,
        )
    except RewriteError as exc:
        raise fail(400, str(exc))
    except Exception as exc:  # noqa: BLE001 - LLM/校验异常原样回显
        session.rollback()
        raise fail(502, f"改写失败：{type(exc).__name__}: {exc}")
    session.commit()
    return _public(row, full=True)


@router.get("")
def items(
    session: SessionDep,
    resume_id: Optional[int] = None,
    job_id: Optional[int] = None,
    limit: int = 30,
) -> dict[str, Any]:
    stmt = select(Rewrite).order_by(Rewrite.id.desc()).limit(max(1, min(limit, 200)))
    if resume_id:
        stmt = stmt.where(Rewrite.resume_id == resume_id)
    if job_id:
        stmt = stmt.where(Rewrite.job_id == job_id)
    return {"items": [_public(r) for r in session.scalars(stmt).all()]}


@router.get("/{rewrite_id}")
def detail(rewrite_id: int, session: SessionDep) -> dict[str, Any]:
    return _public(_require(session, rewrite_id), full=True)


@router.get("/{rewrite_id}/preview")
def preview(rewrite_id: int, session: SessionDep, deliverable: bool = False) -> dict[str, Any]:
    """网页预览。``deliverable=true`` 时隐去审计章节，得到可直接投递的版本。"""

    row = _require(session, rewrite_id)
    markdown = row.markdown or render_markdown(row.result or {})
    return {
        "id": row.id,
        "markdown": markdown if not deliverable else row.markdown,
        "html": render_html(markdown, title=row.job_title or "简历", hide_audit=deliverable),
    }


@router.get("/{rewrite_id}/raw.html")
def preview_page(rewrite_id: int, session: SessionDep, deliverable: bool = False) -> HTMLResponse:
    """整页 HTML，供「在新窗口打开」与打印成 PDF 使用（JSON 接口只能喂给内嵌 iframe）。"""

    row = _require(session, rewrite_id)
    markdown = row.markdown or render_markdown(row.result or {})
    return HTMLResponse(render_html(markdown, title=row.job_title or "简历", hide_audit=deliverable))


@router.delete("/{rewrite_id}")
def remove(rewrite_id: int, session: SessionDep) -> dict[str, Any]:
    row = _require(session, rewrite_id)
    session.delete(row)
    session.commit()
    return {"deleted": rewrite_id}


class ExportRequest(BaseModel):
    format: str = Field(default="docx", pattern="^(md|html|docx|pdf)$")
    deliverable: bool = True


@router.post("/{rewrite_id}/export")
async def export(rewrite_id: int, req: ExportRequest, session: SessionDep) -> dict[str, Any]:
    row = _require(session, rewrite_id)
    cfg = get_config()
    try:
        path = await export_rewrite(row, req.format, out_dir=cfg.export_dir, deliverable=req.deliverable)
    except ExportError as exc:
        raise fail(502, str(exc))
    except Exception as exc:  # noqa: BLE001
        raise fail(502, f"导出失败：{type(exc).__name__}: {exc}")
    return {"file": path.name, "path": str(path), "size": path.stat().st_size, "download": f"/api/exports/{path.name}"}
