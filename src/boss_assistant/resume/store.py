"""简历库的增删改查与「事实确认」流程。

人工编辑只允许改**文本**，不允许改 ``id``：改写记录里的 ``fact_refs``
依赖这些 id 做溯源，id 变了历史审计就废了。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..db.models import Resume, Rewrite, utcnow
from .models import Profile, fact_index, needs_confirmation
from .parse import ParseError, ensure_ids, extract_text


def list_resumes(session: Session) -> list[Resume]:
    return list(session.scalars(select(Resume).order_by(Resume.is_active.desc(), Resume.updated_at.desc())).all())


def get_resume(session: Session, resume_id: int) -> Optional[Resume]:
    return session.get(Resume, resume_id)


def active_resume(session: Session) -> Optional[Resume]:
    row = session.scalar(select(Resume).where(Resume.is_active.is_(True)).order_by(Resume.updated_at.desc()).limit(1))
    if row is not None:
        return row
    return session.scalar(select(Resume).order_by(Resume.updated_at.desc()).limit(1))


def create_resume(
    session: Session,
    *,
    name: str,
    raw_text: str = "",
    profile: Optional[dict[str, Any]] = None,
    source_file: str = "",
    source_type: str = "upload",
    activate: bool = True,
) -> Resume:
    if activate:
        session.execute(update(Resume).values(is_active=False))
    row = Resume(
        name=name.strip() or "未命名简历",
        raw_text=raw_text,
        profile=ensure_ids(profile or {}),
        source_file=source_file,
        source_type=source_type,
        is_active=activate,
    )
    session.add(row)
    session.flush()
    return row


def activate(session: Session, resume_id: int) -> Optional[Resume]:
    row = session.get(Resume, resume_id)
    if row is None:
        return None
    session.execute(update(Resume).values(is_active=False))
    row.is_active = True
    session.flush()
    return row


def delete_resume(session: Session, resume_id: int) -> bool:
    row = session.get(Resume, resume_id)
    if row is None:
        return False
    for rewrite in session.scalars(select(Rewrite).where(Rewrite.resume_id == resume_id)).all():
        session.delete(rewrite)
    session.delete(row)
    session.flush()
    return True


def update_profile(session: Session, resume_id: int, profile: dict[str, Any], *, confirmed: Optional[bool] = None) -> Resume:
    row = session.get(Resume, resume_id)
    if row is None:
        raise KeyError(f"简历 {resume_id} 不存在")
    merged = _merge_profile(row.profile or {}, profile)
    row.profile = ensure_ids(merged)
    if confirmed is not None:
        row.facts_confirmed = confirmed
    row.updated_at = utcnow()
    session.flush()
    return row


def _merge_profile(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """按 id 对齐合并：保留旧 id，新出现的条目直接采纳，删掉的才移除。"""

    sections = ("skills", "experiences", "projects", "education", "certificates", "awards", "others")
    merged = dict(old)
    for section in sections:
        new_items = new.get(section)
        if not isinstance(new_items, list):
            continue
        old_items = {str(i.get("id")): i for i in (old.get(section) or []) if isinstance(i, dict) and i.get("id")}
        kept: list[dict[str, Any]] = []
        for index, item in enumerate(new_items, start=1):
            if not isinstance(item, dict):
                continue
            item = dict(item)
            item_id = str(item.get("id") or "")
            predecessor = old_items.get(item_id)
            if predecessor is None:
                item["id"] = item_id or f"{section[:-1][:4]}-{index}"
            else:
                item["id"] = item_id
                item["bullets"] = _merge_bullets(predecessor.get("bullets") or [], item.get("bullets") or [])
            kept.append(item)
        merged[section] = kept
    for section in ("basic", "summary"):
        if isinstance(new.get(section), dict):
            merged[section] = {**(old.get(section) or {}), **new[section]}
    return merged


def _merge_bullets(old: list[Any], new: list[Any]) -> list[dict[str, Any]]:
    old_ids = {str(b.get("id")): b for b in old if isinstance(b, dict) and b.get("id")}
    out: list[dict[str, Any]] = []
    for index, bullet in enumerate(new, start=1):
        if not isinstance(bullet, dict):
            continue
        bullet = dict(bullet)
        b_id = str(bullet.get("id") or "")
        if b_id not in old_ids:
            bullet["id"] = b_id or f"b{index}"
        out.append(bullet)
    return out


def resume_summary(row: Resume, *, include_profile: bool = True) -> dict[str, Any]:
    profile = row.profile or {}
    facts = fact_index(profile)
    return {
        "id": row.id,
        "name": row.name,
        "source_type": row.source_type,
        "source_file": row.source_file,
        "is_active": row.is_active,
        "facts_confirmed": row.facts_confirmed,
        "fact_count": len(facts),
        "counts": {
            "skills": len(profile.get("skills") or []),
            "experiences": len(profile.get("experiences") or []),
            "projects": len(profile.get("projects") or []),
            "education": len(profile.get("education") or []),
            "certificates": len(profile.get("certificates") or []),
        },
        "needs_confirmation": needs_confirmation(profile),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "profile": profile if include_profile else {},
        "raw_text": row.raw_text if include_profile else "",
    }


def save_upload(target_dir: Path, filename: str, content: bytes, *, max_mb: int, allowed_ext: list[str]) -> Path:
    suffix = Path(filename or "resume.txt").suffix.lower()
    if allowed_ext and suffix not in allowed_ext:
        raise ParseError(f"仅支持 {', '.join(allowed_ext)}，收到的是 {suffix or '无扩展名'}")
    if len(content) > max_mb * 1024 * 1024:
        raise ParseError(f"文件超过 {max_mb}MB 限制")
    if not content:
        raise ParseError("上传内容为空")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_stem = "".join(ch for ch in Path(filename).stem if ch.isalnum() or ch in "-_")[:40] or "resume"
    path = target_dir / f"{stamp}-{safe_stem}{suffix}"
    path.write_bytes(content)
    return path


async def ingest_file(
    session: Session,
    path: Path,
    *,
    name: str = "",
    provider_id: Optional[int] = None,
    temperature: Optional[float] = None,
) -> tuple[Resume, dict[str, Any]]:
    """落盘文件 → 抽文本 → LLM 结构化 → 建简历记录。"""

    from .parse import profile_from_text

    text, mode = extract_text(path)
    profile, meta, version = await profile_from_text(session, text, provider_id=provider_id, temperature=temperature)
    row = create_resume(
        session,
        name=name or path.stem,
        raw_text=text,
        profile=profile.model_dump(),
        source_file=str(path),
        source_type="upload",
    )
    return row, {"chars": len(text), "extractor": mode, "llm": meta, "prompt_version": version}


async def ingest_text(
    session: Session,
    *,
    name: str,
    text: str,
    provider_id: Optional[int] = None,
    temperature: Optional[float] = None,
) -> tuple[Resume, dict[str, Any]]:
    from .parse import profile_from_text

    profile, meta, version = await profile_from_text(
        session, text, provider_id=provider_id, temperature=temperature, source="text"
    )
    row = create_resume(session, name=name, raw_text=text, profile=profile.model_dump(), source_type="manual")
    return row, {"chars": len(text), "llm": meta, "prompt_version": version}


def create_from_profile(session: Session, *, name: str, text: str, profile: dict[str, Any]) -> Resume:
    """跳过 LLM，直接落库（CLI 测试或手工录入用）。"""

    return create_resume(session, name=name, raw_text=text, profile=profile, source_type="manual")
