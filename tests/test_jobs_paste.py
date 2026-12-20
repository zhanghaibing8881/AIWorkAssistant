"""手工粘贴 JD 的入库回归。

曾经踩过：站点没给 site_job_id 时，代码把 dict 传给了按属性取值的 fingerprint()，
`/api/jobs/paste` 直接 500；同时同一份 JD 反复粘贴会重复入库。两条都必须锁住。
"""

from __future__ import annotations

from ai_work_assistant.jobs.service import fingerprint

JD = """【高级后端开发工程师（支付方向）】
职责：
1. 负责支付与结算系统的架构设计与核心开发，保障资金链路一致性；
2. 参与高并发交易场景的性能优化，负责慢查询治理与缓存体系建设；
3. 主导服务可观测性建设（日志、指标、链路追踪），提升故障定位效率。
要求：5 年以上后端经验，精通 Python，熟悉 MySQL 与 Redis，有 Kubernetes 生产环境经验。
"""


def test_fingerprint_accepts_dict_and_object() -> None:
    fields = {"site": "manual", "site_job_id": "", "title": "A", "company": "B"}

    class Row:
        site = "manual"
        site_job_id = ""
        title = "A"
        company = "B"

    assert fingerprint(fields) == fingerprint(Row())
    assert len(fingerprint(fields)) == 16


def test_paste_without_site_job_id_still_gets_an_id(client) -> None:
    resp = client.post(
        "/api/jobs/paste",
        json={"jd_text": JD, "title": "高级后端开发工程师", "company": "示例公司", "city": "北京"},
    )
    assert resp.status_code == 200, resp.text
    job = resp.json()
    assert job["site"] == "manual"
    assert job["site_job_id"], "无站点 id 时必须用指纹兜底，否则去重失效"
    assert job["title"] == "高级后端开发工程师"
    assert job["has_detail"] is True  # JD 足够长，视为已有详情


def test_paste_same_jd_twice_is_not_duplicated(client) -> None:
    payload = {"jd_text": JD, "title": "重复粘贴测试", "company": "同一家"}
    first = client.post("/api/jobs/paste", json=payload).json()
    second = client.post("/api/jobs/paste", json=payload).json()
    assert first["id"] == second["id"]

    listed = client.get("/api/jobs", params={"keyword": "重复粘贴测试"}).json()
    assert listed["total"] == 1


def test_paste_different_company_creates_separate_job(client) -> None:
    a = client.post("/api/jobs/paste", json={"jd_text": JD, "title": "同岗位", "company": "甲公司"}).json()
    b = client.post("/api/jobs/paste", json={"jd_text": JD, "title": "同岗位", "company": "乙公司"}).json()
    assert a["id"] != b["id"]


def test_paste_rejects_short_jd(client) -> None:
    resp = client.post("/api/jobs/paste", json={"jd_text": "太短", "title": "x"})
    assert resp.status_code == 422


def test_records_without_url_do_not_overwrite_each_other(client) -> None:
    """空 url 不能当匹配条件：否则同站所有无链接记录命中同一行，职位互相覆盖。"""

    from ai_work_assistant.db import new_session
    from ai_work_assistant.db.models import Job
    from ai_work_assistant.jobs.service import upsert_jobs
    from sqlalchemy import select

    records = [
        {"site_job_id": f"n{i}", "title": f"职位{i}", "company": "丙丙公司", "salary_text": "20-30K"}
        for i in range(3)
    ]
    with new_session() as session:
        found, created = upsert_jobs(session, "job51", records)
        session.commit()
    assert (found, created) == (3, 3)
    with new_session() as session:
        rows = session.scalars(select(Job).where(Job.site == "job51", Job.company == "丙丙公司")).all()
    assert {r.title for r in rows} == {"职位0", "职位1", "职位2"}, [r.title for r in rows]
