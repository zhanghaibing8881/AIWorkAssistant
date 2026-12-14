"""职位层：抓取编排、筛选、匹配。"""

from .filter import JobFilter, apply_filter, education_level, experience_years, job_to_dict
from .match import analyze_jd, analyze_jd_text, evidence_for, local_score, llm_score, match_jobs
from .salary import Salary, parse_salary
from .service import (
    SearchWorker,
    enqueue_search,
    get_search_worker,
    list_runs,
    set_site_state,
    upsert_jobs,
)

__all__ = [
    "JobFilter",
    "apply_filter",
    "experience_years",
    "education_level",
    "job_to_dict",
    "analyze_jd",
    "analyze_jd_text",
    "evidence_for",
    "local_score",
    "llm_score",
    "match_jobs",
    "Salary",
    "parse_salary",
    "SearchWorker",
    "get_search_worker",
    "enqueue_search",
    "list_runs",
    "upsert_jobs",
    "set_site_state",
]
