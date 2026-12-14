"""职位接口：搜索入队、队列状态、本地筛选、详情、标记、粘贴 JD、匹配。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ...config import get_config
from ...db.models import Job, SearchRun, utcnow
from ..deps import SessionDep, fail
from ...jobs import (
    JobFilter,
    analyze_jd_text,
    apply_filter,
    enqueue_search,
    get_search_worker,
    job_to_dict,
    list_runs,
    local_score,
    match_jobs,
    upsert_jobs,
)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _get_job(session, job_id: int) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise fail(404, f"职位不存在：{job_id}")
    return job


# ---------------- 抓取队列 ----------------
class SearchRequest(BaseModel):
    keyword: str = Field(..., min_length=1, max_length=100)
    city: str = ""
    sites: list[str] = Field(default_factory=list)
    pages: Optional[int] = Field(default=None, ge=1, le=20)
    detail_limit: Optional[int] = Field(default=None, ge=0, le=60)
    force: bool = False


@router.post("/search")
def search(req: SearchRequest, session: SessionDep) -> dict[str, Any]:
    """只入队；真正执行由后台 worker 串行消费，界面据此区分「排队中/执行中」。"""

    runs = enqueue_search(
        session,
        keyword=req.keyword.strip(),
        city=req.city.strip(),
        sites=req.sites or None,
        pages=req.pages,
        detail_limit=req.detail_limit,
        force=req.force,
    )
    if not runs:
        raise fail(400, "没有可用站点，请在 config/sites/ 下启用至少一个")
    session.commit()
    get_search_worker().notify()
    return {"queued": [_run_brief(r) for r in runs], "count": len(runs)}


def _run_brief(row) -> dict[str, Any]:
    return {"id": row.id, "site": row.site, "keyword": row.keyword, "city": row.city, "status": row.status, "stage": row.stage}


@router.get("/runs")
def runs(session: SessionDep, limit: int = 30) -> dict[str, Any]:
    rows = list_runs(session, limit=max(1, min(limit, 200)))
    worker = get_search_worker()
    task = worker._task
    return {
        "runs": rows,
        "worker": {
            "running": bool(task is not None and not task.done()),
            "active_run": worker.active_run,
        },
    }


@router.get("/queue")
def queue(session: SessionDep) -> dict[str, Any]:
    """排队数与执行数分开返回，前端不得把「排队中」显示成「执行中」。

    另外给出近 ``scraping.queue_recent_hours`` 小时的增量计数：累计值只说明「曾经失败过」，
    拿它判断当下健康度会让红点在问题修好几天后仍然赖在界面上。
    """

    hours = get_config().scraping.queue_recent_hours
    stat = dict(
        session.execute(select(SearchRun.status, func.count(SearchRun.id)).group_by(SearchRun.status)).all()
    )
    since = utcnow() - timedelta(hours=hours)
    recent = dict(
        session.execute(
            select(SearchRun.status, func.count(SearchRun.id))
            .where(SearchRun.finished_at >= since)
            .group_by(SearchRun.status)
        ).all()
    )
    return {
        "queued": int(stat.get("queued", 0)),
        "running": int(stat.get("running", 0)),
        "succeeded": int(stat.get("succeeded", 0)),
        "failed": int(stat.get("failed", 0)),
        "skipped": int(stat.get("skipped", 0)),
        "recent_hours": hours,
        "recent_failed": int(recent.get("failed", 0)),
        "recent_succeeded": int(recent.get("succeeded", 0)),
    }


# ---------------- 列表与筛选 ----------------
@router.get("")
def list_jobs(
    session: SessionDep,
    keyword: str = "",
    sites: str = "",
    cities: str = "",
    include: str = "",
    exclude: str = "",
    salary_min_k: Optional[float] = None,
    salary_max_k: Optional[float] = None,
    experience_max_years: Optional[int] = None,
    education_max: Optional[str] = None,
    favorite: Optional[bool] = None,
    status: Optional[str] = None,
    has_jd: Optional[bool] = None,
    within_days: Optional[int] = None,
    sort: str = "updated",
    order: str = "desc",
    limit: int = 60,
    offset: int = 0,
) -> dict[str, Any]:
    flt = JobFilter(
        keyword=keyword,
        sites=[s for s in sites.split(",") if s],
        cities=[s for s in cities.split(",") if s],
        include=[s for s in include.split(",") if s],
        exclude=[s for s in exclude.split(",") if s],
        salary_min_k=salary_min_k,
        salary_max_k=salary_max_k,
        experience_max_years=experience_max_years,
        education_max=education_max,
        favorite=favorite,
        status=status,
        has_jd=has_jd,
        within_days=within_days,
        sort=sort,
        order=order,
        limit=max(1, min(limit, 300)),
        offset=max(0, offset),
    )
    rows, total = apply_filter(session, flt)
    return {
        "items": [job_to_dict(j) for j in rows],
        "total": total,
        "filter": flt.model_dump(),
    }


@router.get("/facets")
def facets(session: SessionDep) -> dict[str, Any]:
    """筛选面板用的聚合信息：站点分布、城市分布、状态分布。"""

    sites = session.execute(select(Job.site, func.count(Job.id)).group_by(Job.site)).all()
    cities = session.execute(
        select(Job.city, func.count(Job.id)).where(Job.city != "").group_by(Job.city).order_by(func.count(Job.id).desc()).limit(30)
    ).all()
    statuses = session.execute(select(Job.status, func.count(Job.id)).group_by(Job.status)).all()
    return {
        "sites": [{"site": s or "", "count": int(c)} for s, c in sites],
        "cities": [{"city": s or "", "count": int(c)} for s, c in cities],
        "statuses": [{"status": s or "", "count": int(c)} for s, c in statuses],
        "total": int(session.scalar(select(func.count(Job.id))) or 0),
    }


@router.get("/{job_id}")
def get_job(job_id: int, session: SessionDep, resume_id: Optional[int] = None) -> dict[str, Any]:
    job = _get_job(session, job_id)
    data = job_to_dict(job, with_raw=True)
    if resume_id:
        from ...resume import get_resume
        from ...resume.models import Profile

        row = get_resume(session, resume_id)
        if row is not None:
            profile = Profile.from_raw(row.profile or {}).model_dump()
            score, reason = local_score(job, profile)
            data["local_match"] = {"score": score, "reason": reason, "resume_id": row.id}
    return data


class JobPatch(BaseModel):
    favorite: Optional[bool] = None
    status: Optional[str] = None
    notes: Optional[str] = None


@router.patch("/{job_id}")
def patch_job(job_id: int, req: JobPatch, session: SessionDep) -> dict[str, Any]:
    job = _get_job(session, job_id)
    if req.favorite is not None:
        job.favorite = req.favorite
    if req.status is not None:
        if req.status not in {"new", "interested", "applied", "done", "ignored"}:
            raise fail(400, "status 只能是 new/interested/applied/done/ignored")
        job.status = req.status
    if req.notes is not None:
        job.notes = req.notes
    session.commit()
    return job_to_dict(job)


@router.delete("/{job_id}")
def delete_job(job_id: int, session: SessionDep) -> dict[str, Any]:
    job = _get_job(session, job_id)
    session.delete(job)
    session.commit()
    return {"deleted": job_id}


# ---------------- 详情、JD 分析、匹配 ----------------
@router.post("/{job_id}/detail")
async def fetch_detail(job_id: int, session: SessionDep) -> dict[str, Any]:
    """按需补抓单条职位详情（不经过队列，走独立请求）。"""

    job = _get_job(session, job_id)
    from ...scraping import ScrapeError, get_adapters

    try:
        detail = await get_adapters().fetch_detail(job.site, {"site_job_id": job.site_job_id, "url": job.url})
    except ScrapeError as exc:
        raise fail(502, str(exc))
    if detail:
        for key in ("jd_text", "company", "city", "experience", "education", "salary_text"):
            if detail.get(key):
                setattr(job, key, str(detail[key]))
        welfare = detail.get("welfare") or detail.get("labels")
        if isinstance(welfare, list) and welfare:
            job.labels = list(dict.fromkeys([*(job.labels or []), *[str(x) for x in welfare]]))[:20]
        job.has_detail = bool((job.jd_text or "") and len(job.jd_text) > 120)
        session.commit()
    return job_to_dict(job, with_raw=True)


@router.post("/{job_id}/analyze")
async def analyze(job_id: int, session: SessionDep, provider_id: Optional[int] = None) -> dict[str, Any]:
    job = _get_job(session, job_id)
    if not (job.jd_text or job.brief).strip():
        raise fail(400, "该职位没有 JD 文本，请先补抓详情")
    from ...jobs import analyze_jd

    try:
        data = await analyze_jd(session, job, provider_id=provider_id)
    except Exception as exc:  # noqa: BLE001 - LLM 错误原样回给界面
        raise fail(502, f"JD 拆解失败：{exc}")
    session.commit()
    return {"job_id": job.id, "requirements": data.get("requirements") or [], "summary": data.get("summary", ""), "mode": data.get("mode", "llm")}


class PasteRequest(BaseModel):
    title: str = ""
    company: str = ""
    city: str = ""
    salary_text: str = ""
    url: str = ""
    jd_text: str = Field(..., min_length=20)
    source: str = "paste"


@router.post("/paste")
async def paste(req: PasteRequest, session: SessionDep) -> dict[str, Any]:
    """手工粘贴一条 JD 入库，用于站外职位或临时试验。"""

    record = {
        "site_job_id": "",
        "title": req.title or "粘贴的职位",
        "company": req.company,
        "city": req.city,
        "salary_text": req.salary_text,
        "url": req.url,
        "jd_text": req.jd_text,
        "brief": req.jd_text[:200],
    }
    found, created = upsert_jobs(session, "manual", [record], source=req.source)
    session.commit()
    del found, created
    job = session.scalar(select(Job).where(Job.site == "manual").order_by(Job.id.desc()).limit(1))
    if job is None:
        raise fail(500, "入库失败")
    return job_to_dict(job)


class MatchRequest(BaseModel):
    resume_id: Optional[int] = None
    job_ids: list[int] = Field(default_factory=list)
    limit: int = Field(default=20, ge=1, le=100)
    use_llm: bool = True
    provider_id: Optional[int] = None


@router.post("/match")
async def match(req: MatchRequest, session: SessionDep) -> dict[str, Any]:
    from ...resume import active_resume, get_resume

    row = get_resume(session, req.resume_id) if req.resume_id else active_resume(session)
    if row is None:
        raise fail(400, "还没有简历，请先上传")
    try:
        items = await match_jobs(
            session,
            row,
            job_ids=req.job_ids or None,
            limit=req.limit,
            use_llm=req.use_llm,
            provider_id=req.provider_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise fail(502, f"匹配失败：{exc}")
    return {"resume_id": row.id, "resume_name": row.name, "items": items}


class AnalyzeTextRequest(BaseModel):
    jd_text: str = Field(..., min_length=20)
    job_title: str = ""
    company: str = ""
    city: str = ""
    salary_text: str = ""
    provider_id: Optional[int] = None


@router.post("/analyze-text")
async def analyze_text(req: AnalyzeTextRequest, session: SessionDep) -> dict[str, Any]:
    """纯文本 JD 拆解（不落库），供改写工作台即时预览要求清单。"""

    try:
        data = await analyze_jd_text(
            session,
            job_title=req.job_title,
            company=req.company,
            city=req.city,
            salary_text=req.salary_text,
            jd_text=req.jd_text,
            provider_id=req.provider_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise fail(502, f"JD 拆解失败：{exc}")
    return {
        "requirements": data.get("requirements") or [],
        "summary": data.get("summary", ""),
        "risks": data.get("risks", []),
        "meta": data.get("meta", {}),
        "prompt_version": data.get("prompt_version", ""),
    }
