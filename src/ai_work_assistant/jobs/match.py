"""职位 ↔ 简历 匹配打分。

两条路径：
  * :func:`local_score` —— 纯本地、确定性、零成本，用于列表排序与粗筛；
    不做任何「模型觉得你合适」的猜测，只统计 JD 里出现了哪些你确实写过的词。
  * :func:`llm_score` —— 用 ``jd_analyze`` 模板拆出带权重要求清单，
    再逐条到事实库里找证据，命中才算分；结果连同依据一起存库。

两者都只写入 ``Job.match_score / match_reason``，不会改动简历内容。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import Job, Resume
from ..llm.prompts import render
from ..llm.service import complete_json
from ..resume.models import fact_index, profile_keywords
from .filter import _blob  # 复用同一套文本拼接口径

_STOP = {
    "我们", "你的", "负责", "优先", "要求", "工作", "能力", "经验", "团队",
    "岗位", "职责", "任职", "基本", "良好", "较强", "熟悉", "了解", "掌握",
    "the", "and", "for", "with", "you", "will", "this", "that", "from",
}


def _jd_terms(text: str) -> set[str]:
    terms: set[str] = set()
    for token in re.findall(r"[A-Za-z][A-Za-z0-9\+\#\.]{1,18}", text or ""):
        low = token.lower().strip(".")
        if len(low) >= 2 and low not in _STOP:
            terms.add(low)
    for chunk in re.findall(r"[\u4e00-\u9fff]{3,10}", text or ""):
        if chunk not in _STOP:
            terms.add(chunk)
    return terms


def local_score(job: Job, profile: dict[str, Any]) -> tuple[float, str]:
    facts = fact_index(profile)
    haystack = _blob(job)
    if not haystack.strip():
        return 0.0, "职位没有可比较的文本"
    jd_terms = {t for t in _jd_terms(haystack) if len(t) >= 2}
    hits: list[str] = []
    for keyword in profile_keywords(profile):
        low = keyword.lower()
        if len(low) < 2 or low in _STOP:
            continue
        if low in haystack or low in jd_terms:
            hits.append(keyword)
    if not hits:
        return 0.0, "JD 中未出现你事实库里已有的关键词"
    covered = len({h.lower() for h in hits})
    base = min(1.0, covered / max(6, len(jd_terms) * 0.35)) if jd_terms else 0.4
    score = round(base * 100, 1)
    reason = "命中的已有能力：" + "、".join(hits[:12])
    return score, reason


async def analyze_jd_text(
    session: Session,
    *,
    job_title: str = "",
    company: str = "",
    city: str = "",
    salary_text: str = "",
    jd_text: str = "",
    provider_id: Optional[int] = None,
) -> dict[str, Any]:
    """把一段 JD 原文拆成带权重的要求清单（不落库，用于粘贴的 JD）。"""

    system, user, version = render(
        session,
        "jd_analyze",
        {
            "job_title": job_title or "",
            "company": company or "",
            "city": city or "",
            "salary_text": salary_text or "",
            "jd_text": (jd_text or "")[:12000],
        },
    )
    data, meta = await complete_json(session, system=system, user=user, provider_id=provider_id)
    requirements = data.get("requirements") if isinstance(data, dict) else []
    return {
        "requirements": requirements or [],
        "summary": (data or {}).get("position_summary", "") if isinstance(data, dict) else "",
        "risks": (data or {}).get("screening_risks", []) if isinstance(data, dict) else [],
        "meta": meta,
        "prompt_version": version,
    }


async def analyze_jd(session: Session, job: Job, *, provider_id: Optional[int] = None) -> dict[str, Any]:
    """拆解 JD 要求清单，缓存在 ``Job.raw['jd_requirements']`` 里避免重复调用。"""

    cached = (job.raw or {}).get("jd_requirements")
    if cached:
        return {"requirements": cached, "summary": (job.raw or {}).get("jd_summary", ""), "cached": True}
    data = await analyze_jd_text(
        session,
        job_title=job.title or "",
        company=job.company or "",
        city=job.city or "",
        salary_text=job.salary_text or "",
        jd_text=job.jd_text or job.brief or "",
        provider_id=provider_id,
    )
    requirements = data.get("requirements") or []
    if requirements:
        job.raw = {
            **(job.raw or {}),
            "jd_requirements": requirements,
            "jd_summary": data.get("summary", ""),
            "jd_meta": data.get("meta"),
        }
        session.flush()
    return data


def evidence_for(requirement: dict[str, Any], facts: dict[str, str]) -> tuple[list[str], list[str]]:
    """在事实库里为一条 JD 要求找证据，返回 (fact_id 列表, 命中词)。"""

    keywords = [str(k).lower() for k in (requirement.get("keywords") or []) if str(k).strip()]
    text = str(requirement.get("requirement") or "")
    keywords.extend(t.lower() for t in re.findall(r"[A-Za-z][A-Za-z0-9\+\#\.]{1,18}", text))
    keywords.extend(re.findall(r"[\u4e00-\u9fff]{2,8}", text))
    keywords = [k for k in dict.fromkeys(keywords) if len(k) >= 2 and k not in _STOP]

    matched_ids: list[str] = []
    matched_words: list[str] = []
    for fact_id, fact_text in facts.items():
        lowered = fact_text.lower()
        hit = [k for k in keywords if k in lowered]
        if hit:
            matched_ids.append(fact_id)
            matched_words.extend(hit)
    return matched_ids[:12], list(dict.fromkeys(matched_words))[:8]


async def llm_score(session: Session, job: Job, profile: dict[str, Any], *, provider_id: Optional[int] = None) -> dict[str, Any]:
    analysis = await analyze_jd(session, job, provider_id=provider_id)
    requirements = analysis.get("requirements") or []
    facts = fact_index(profile)
    details: list[dict[str, Any]] = []
    total_weight = 0
    got_weight = 0.0
    for item in requirements:
        if not isinstance(item, dict):
            continue
        weight = float(item.get("weight") or 1)
        total_weight += weight
        fact_ids, words = evidence_for(item, facts)
        if fact_ids:
            got_weight += weight * min(1.0, 0.6 + 0.15 * len(fact_ids))
        details.append(
            {
                "id": item.get("id", ""),
                "requirement": item.get("requirement", ""),
                "category": item.get("category", ""),
                "weight": weight,
                "covered": bool(fact_ids),
                "fact_ids": fact_ids,
                "keywords": words,
            }
        )
    score = round(got_weight / total_weight * 100, 1) if total_weight else local_score(job, profile)[0]
    covered = [d for d in details if d["covered"]]
    missing = [d for d in details if not d["covered"] and d["weight"] >= 3]
    reasons = [f"✓ {d['requirement']}" for d in covered[:6]] + [f"✗ {d['requirement']}" for d in missing[:6]]
    return {
        "score": score,
        "reason": "\n".join(reasons),
        "details": details,
        "summary": analysis.get("summary", ""),
        "mode": "llm" if requirements else "local",
    }


async def match_jobs(
    session: Session,
    resume: Resume,
    *,
    job_ids: Optional[list[int]] = None,
    limit: int = 20,
    use_llm: bool = True,
    provider_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    from ..resume.models import Profile

    profile = Profile.from_raw(resume.profile or {}).model_dump()
    stmt = select(Job).order_by(Job.last_seen_at.desc()).limit(limit if not job_ids else len(job_ids))
    if job_ids:
        stmt = select(Job).where(Job.id.in_(job_ids))
    jobs = list(session.scalars(stmt).all())
    out: list[dict[str, Any]] = []
    for job in jobs:
        if use_llm and (job.jd_text or job.brief):
            try:
                result = await llm_score(session, job, profile, provider_id=provider_id)
            except Exception as exc:  # LLM 不可用时退回本地打分，不阻塞列表
                score, reason = local_score(job, profile)
                result = {"score": score, "reason": reason + f"\n（JD 拆解失败，已退回本地匹配：{exc}）", "details": [], "mode": "local"}
        else:
            score, reason = local_score(job, profile)
            result = {"score": score, "reason": reason, "details": [], "mode": "local"}
        job.match_score = result["score"]
        job.match_reason = result["reason"]
        session.flush()
        entry = {"job_id": job.id, "title": job.title, "company": job.company, **result}
        out.append(entry)
    session.commit()
    out.sort(key=lambda x: x["score"], reverse=True)
    return out
