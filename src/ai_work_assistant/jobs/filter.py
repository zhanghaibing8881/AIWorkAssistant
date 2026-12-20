"""本地筛选引擎。

站点自带的筛选参数（薪资档、经验档、城市码）各家写法不同、改版频繁，
所以本项目**只把关键词和城市交给站点**，其余筛选统一在本地库上做，
换来三件事：跨站点可比、筛选可复用、改版不用改代码。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db.models import Job

# 经验档位 → 需要的最少年限
_EXP_RANGE_RE = re.compile(r"(\d+)\s*-\s*(\d+)\s*年")
_EXP_MIN_RE = re.compile(r"(\d+)\s*年\s*以\s*上")
_EXP_ANY_RE = re.compile(r"(不限|无需|应届|在校|实习|无经验)")

_EDU_ORDER = {"不限": 0, "中专": 1, "高中": 1, "大专": 2, "本科": 3, "硕士": 4, "研究生": 4, "博士": 5}

# 单次筛选最多载入多少条再做本地判断，避免全表扫描失控
_SCAN_LIMIT = 3000


def experience_years(text: str) -> Optional[int]:
    """把「3-5年」「5年以上」「经验不限」折算成门槛年限；无法判断返回 None。"""

    if not text:
        return None
    if _EXP_ANY_RE.search(text):
        return 0
    match = _EXP_RANGE_RE.search(text)
    if match:
        return int(match.group(1))
    match = _EXP_MIN_RE.search(text)
    if match:
        return int(match.group(1))
    if "年" in text:
        digits = re.search(r"(\d+)", text)
        if digits:
            return int(digits.group(1))
    return None


def education_level(text: str) -> Optional[int]:
    if not text:
        return None
    for name, level in _EDU_ORDER.items():
        if name in text:
            return level
    return None


class JobFilter(BaseModel):
    keyword: str = ""
    sites: list[str] = Field(default_factory=list)
    cities: list[str] = Field(default_factory=list)
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    salary_min_k: Optional[float] = None
    salary_max_k: Optional[float] = None
    experience_max_years: Optional[int] = None
    education_max: Optional[str] = None
    favorite: Optional[bool] = None
    status: Optional[str] = None
    has_jd: Optional[bool] = None
    within_days: Optional[int] = None
    sort: str = "updated"  # updated / salary / match / title / site / seen
    order: str = "desc"
    limit: int = 60
    offset: int = 0

    @property
    def sort_column(self) -> str:
        return self.sort if self.sort in {"updated", "salary", "match", "title", "site", "seen"} else "updated"


def _blob(job: Job) -> str:
    parts = [job.title, job.company, job.brief, job.jd_text, job.labels or [], job.district]
    text = " ".join(str(p) for p in parts if p)
    return text.lower()


def apply_filter(session: Session, flt: JobFilter) -> tuple[list[Job], int]:
    """返回 (分页后的职位, 命中总数)。"""

    stmt = select(Job)
    if flt.sites:
        stmt = stmt.where(Job.site.in_(flt.sites))
    if flt.cities:
        stmt = stmt.where(or_(*[Job.city.like(f"%{c}%") for c in flt.cities]))
    if flt.favorite is not None:
        stmt = stmt.where(Job.favorite.is_(flt.favorite))
    if flt.status:
        stmt = stmt.where(Job.status == flt.status)
    if flt.has_jd:
        stmt = stmt.where(func.length(Job.jd_text) > 40)
    if flt.within_days:
        stmt = stmt.where(Job.last_seen_at >= datetime.utcnow() - timedelta(days=flt.within_days))
    if flt.keyword:
        like = f"%{flt.keyword.strip()}%"
        stmt = stmt.where(
            or_(Job.title.like(like), Job.company.like(like), Job.brief.like(like), Job.jd_text.like(like))
        )
    if flt.salary_min_k:
        stmt = stmt.where(Job.salary_max >= int(flt.salary_min_k * 1000))
    if flt.salary_max_k:
        stmt = stmt.where(or_(Job.salary_min.is_(None), Job.salary_min <= int(flt.salary_max_k * 1000)))

    rows = list(session.scalars(stmt.limit(_SCAN_LIMIT)).all())

    if flt.include:
        terms = [t.lower() for t in flt.include if t.strip()]
        rows = [r for r in rows if all(t in _blob(r) for t in terms)]
    if flt.exclude:
        terms = [t.lower() for t in flt.exclude if t.strip()]
        rows = [r for r in rows if not any(t in _blob(r) for t in terms)]
    if flt.experience_max_years is not None:
        cap = flt.experience_max_years
        rows = [r for r in rows if (experience_years(r.experience) is None or experience_years(r.experience) <= cap)]
    if flt.education_max:
        cap = _EDU_ORDER.get(flt.education_max, 99)
        rows = [r for r in rows if (education_level(r.education) is None or education_level(r.education) <= cap)]

    rows.sort(key=_sort_key(flt), reverse=flt.order != "asc")
    total = len(rows)
    return rows[flt.offset : flt.offset + flt.limit], total


def _sort_key(flt: JobFilter):
    column = flt.sort_column

    def key(job: Job) -> tuple[Any, ...]:
        if column == "salary":
            return (job.salary_max or 0, job.salary_min or 0, job.updated_at.timestamp())
        if column == "match":
            return (job.match_score or 0, job.updated_at.timestamp())
        if column == "title":
            return (job.title or "",)
        if column == "site":
            return (job.site or "", job.city or "", job.updated_at.timestamp())
        if column == "seen":
            return (job.last_seen_at.timestamp(),)
        return (job.updated_at.timestamp(), job.id)

    return key


def job_to_dict(job: Job, *, with_raw: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": job.id,
        "site": job.site,
        "site_job_id": job.site_job_id,
        "title": job.title,
        "company": job.company,
        "salary_text": job.salary_text,
        "salary_min": job.salary_min,
        "salary_max": job.salary_max,
        "salary_period_months": job.salary_period_months,
        "city": job.city,
        "district": job.district,
        "experience": job.experience,
        "education": job.education,
        "labels": job.labels or [],
        "brief": job.brief,
        "jd_text": job.jd_text,
        "url": job.url,
        "source": job.source,
        "has_detail": job.has_detail,
        "favorite": job.favorite,
        "status": job.status,
        "notes": job.notes,
        "match_score": job.match_score,
        "match_reason": job.match_reason,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "last_seen_at": job.last_seen_at.isoformat() if job.last_seen_at else None,
    }
    if with_raw:
        data["raw"] = job.raw or {}
    return data
