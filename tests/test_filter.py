"""筛选引擎测试：站点/城市/关键词/薪资/排除词/排序分页。"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from ai_work_assistant.db.models import Base, Job
from ai_work_assistant.jobs.filter import JobFilter, apply_filter


@pytest.fixture()
def session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)
    db = factory()
    yield db
    db.close()


@pytest.fixture()
def jobs(session):
    rows = [
        Job(site="boss", site_job_id="b1", title="高级 Python 后端工程师", company="A", city="杭州",
            salary_min=30000, salary_max=50000, salary_text="30-50K", experience="5-10年", education="本科",
            jd_text="要求 Python、FastAPI、高并发", labels=["技术"], match_score=60),
        Job(site="51job", site_job_id="j1", title="Java 开发工程师", company="B", city="上海",
            salary_min=15000, salary_max=20000, salary_text="15-20K", experience="3-5年", education="大专",
            jd_text="Spring Boot", labels=[], match_score=30),
        Job(site="zhaopin", site_job_id="z1", title="Python 数据工程师", company="C", city="北京",
            salary_min=40000, salary_max=60000, salary_text="40-60K", experience="不限", education="硕士",
            jd_text="ETL、数仓", labels=[], match_score=80),
    ]
    session.add_all(rows)
    session.commit()
    return rows


def test_keyword_matches_title_and_jd(session, jobs) -> None:
    rows, total = apply_filter(session, JobFilter(keyword="Python"))
    assert total == 2
    assert {r.title for r in rows} == {"高级 Python 后端工程师", "Python 数据工程师"}


def test_site_and_city_filters_are_composable(session, jobs) -> None:
    rows, total = apply_filter(session, JobFilter(sites=["boss", "zhaopin"], cities=["杭州", "北京"]))
    assert total == 2


def test_salary_min_k_excludes_lower_ceiling(session, jobs) -> None:
    """要求最低 30K：只有上限 ≥ 30000 的岗位能进来。"""

    _, total = apply_filter(session, JobFilter(salary_min_k=30))
    assert total == 2


def test_exclude_words_remove_jobs(session, jobs) -> None:
    rows, total = apply_filter(session, JobFilter(keyword="工程师", exclude=["Java"]))
    assert total == 2
    assert all("Java" not in r.title for r in rows)


def test_include_requires_all_terms(session, jobs) -> None:
    _, total = apply_filter(session, JobFilter(include=["python", "高并发"]))
    assert total == 1


def test_education_cap_filters_out_higher_requirement(session, jobs) -> None:
    _, total = apply_filter(session, JobFilter(education_max="本科"))
    assert total == 2  # 硕士岗位被排除


def test_sort_by_salary_desc(session, jobs) -> None:
    rows, _ = apply_filter(session, JobFilter(sort="salary", order="desc"))
    assert rows[0].title == "Python 数据工程师"


def test_unknown_sort_falls_back_to_updated(session, jobs) -> None:
    assert JobFilter(sort="nonsense").sort_column == "updated"


def test_pagination_uses_offset(session, jobs) -> None:
    first, total = apply_filter(session, JobFilter(sort="match", order="desc", limit=1))
    second, _ = apply_filter(session, JobFilter(sort="match", order="desc", limit=1, offset=1))
    assert total == 3
    assert first[0].title != second[0].title
