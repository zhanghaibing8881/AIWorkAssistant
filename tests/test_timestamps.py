"""时间戳时区与抓取任务状态回归。

真实事故：SQLite 不保存时区，`started_at` 读出来是 naive，与 ``utcnow()`` 相减抛
``TypeError``。它藏在「标记失败」这一步里，于是 worker 协程被自己的善后代码打死，
界面上一条「执行中」永久卡住、后面排队的站点再也不动。两条都必须锁住：
时间戳读回来永远带时区；worker 善后出错也不许退出。
"""

from __future__ import annotations

import asyncio

from ai_work_assistant.db import new_session
from ai_work_assistant.db.models import Job, SearchRun, SiteState, utcnow
from ai_work_assistant.jobs.service import SearchWorker, enqueue_search


def _enqueue(sites: list[str], keyword: str = "Python", detail_limit: int = 0) -> list[int]:
    with new_session() as session:
        runs = enqueue_search(session, keyword=keyword, city="北京", sites=sites, pages=1, detail_limit=detail_limit)
        session.commit()
        return [r.id for r in runs]


def _run(run_id: int) -> SearchRun:
    with new_session() as session:
        return session.get(SearchRun, run_id)


def test_timestamps_round_trip_as_aware(client) -> None:
    run_id = _enqueue(["job51"])[0]
    row = _run(run_id)
    assert row.created_at is not None and row.created_at.tzinfo is not None
    assert (utcnow() - row.created_at).total_seconds() < 60  # 能直接相减，不炸


def test_mark_failed_on_reloaded_run(client) -> None:
    """最关键的一条：从库里读回来的 run 再标记失败，不得抛异常。"""

    run_id = _enqueue(["job51"])[0]
    with new_session() as session:
        row = session.get(SearchRun, run_id)
        row.status = "running"
        row.stage = "fetching"
        row.started_at = utcnow()
        session.commit()

    worker = SearchWorker()
    worker._mark_failed(run_id, "人为制造的失败")

    row = _run(run_id)
    assert row.status == "failed"
    assert row.stage == "failed"
    assert row.message == "人为制造的失败"
    assert row.elapsed_ms is not None and row.elapsed_ms >= 0


def test_fail_quietly_swallows_secondary_error(client, monkeypatch) -> None:
    worker = SearchWorker()
    monkeypatch.setattr(worker, "_mark_failed", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("库写不进去")))
    worker._fail_quietly(999999, "原始错误")  # 不得抛出


def test_worker_survives_process_crash(client) -> None:
    """抓取过程抛异常：任务必须标失败，worker 必须继续活着。"""

    run_id = _enqueue(["job51"], keyword="survivor")[0]

    async def scenario() -> None:
        worker = SearchWorker()
        seen: list[int] = []

        async def boom(id_: int) -> None:
            seen.append(id_)
            raise RuntimeError("抓取过程炸了")

        worker._process = boom
        task = asyncio.create_task(worker._loop())
        for _ in range(40):
            await asyncio.sleep(0.05)
            if seen:
                break
        assert seen == [run_id]
        assert not task.done(), "worker 被善后异常带走了，队列会永久卡死"

        worker._stopping = True
        worker._wake.set()
        await asyncio.wait_for(task, timeout=10)

    asyncio.run(scenario())

    row = _run(run_id)
    assert row.status == "failed"
    assert "抓取过程炸了" in (row.message or "")


def test_recover_orphans_clears_stale_running(client) -> None:
    run_id = _enqueue(["job51"], keyword="orphan")[0]
    with new_session() as session:
        row = session.get(SearchRun, run_id)
        row.status = "running"
        row.stage = "fetching"
        row.started_at = utcnow()
        session.commit()

    SearchWorker()._recover_orphans()

    row = _run(run_id)
    assert row.status == "failed"
    assert row.stage == "interrupted"


def test_mark_failed_tolerates_missing_start(client) -> None:
    """入队即失败的run 没有 started_at，算耗时时不能炸。"""

    run_id = _enqueue(["job51"], keyword="nostart")[0]
    with new_session() as session:
        row = session.get(SearchRun, run_id)
        row.started_at = None
        session.commit()
    SearchWorker()._mark_failed(run_id, "没有 started_at")
    assert _run(run_id).elapsed_ms == 0


class _StubAdapters:
    """替掉真实浏览器：只决定「这次抓到几条 / 抛出什么异常」。"""

    def __init__(self, records: list[dict], stats: dict) -> None:
        self._records = records
        self._stats = stats
        self.detail_calls: list[str] = []

    async def search(self, site: str, keyword: str, city: str, pages: int):
        return self._records, self._stats

    async def fetch_detail(self, site: str, ref: dict) -> dict:
        self.detail_calls.append(str(ref.get("site_job_id") or ref.get("url")))
        return {"jd_text": "详情里补到的完整岗位职责，" * 20}

    async def close_all(self) -> None:
        return None


def _run_with_stub(client, monkeypatch, records, stats, keyword: str, *, detail_fetch: bool = False, detail_limit: int = 0):
    import ai_work_assistant.scraping as scraping
    from ai_work_assistant.config import get_config
    from ai_work_assistant.jobs.service import SearchWorker as _W

    monkeypatch.setattr(get_config().scraping, "detail_fetch", detail_fetch)
    run_id = _enqueue(["job51"], keyword=keyword, detail_limit=detail_limit)[0]
    stub = _StubAdapters(records, stats)
    monkeypatch.setattr(scraping, "get_adapters", lambda: stub)

    async def scenario() -> None:
        worker = _W()
        await worker._process(run_id)

    asyncio.run(scenario())
    return run_id, stub


def test_zero_records_is_not_reported_as_done(client, monkeypatch) -> None:
    """一条没抓到必须算失败并提示查站点配置，不能标「完成」还声称已登录。"""

    run_id, _stub = _run_with_stub(
        client,
        monkeypatch,
        [],
        {"warnings": ["列表接口与 DOM 均未取到数据（页面标题：空）"], "pages": 1},
        keyword="emptycase",
    )
    row = _run(run_id)
    assert row.status == "failed"
    assert row.stage == "empty"
    assert "页面标题" in (row.message or "")
    assert row.found == 0

    with new_session() as session:
        state = session.query(SiteState).filter(SiteState.site == "job51").one_or_none()
    assert state is None or state.logged_in is not True


def test_records_are_stored_and_marked_done(client, monkeypatch) -> None:
    run_id, stub = _run_with_stub(
        client,
        monkeypatch,
        [{"site_job_id": "x1", "title": "后端工程师", "company": "甲公司", "salary_text": "20-30K", "jd_text": "岗位职责" * 40}],
        {"pages": 1},
        keyword="goodcase",
    )
    row = _run(run_id)
    assert (row.status, row.stage) == ("succeeded", "done")
    assert row.found == 1 and row.stored == 1
    # 「完成」的记录不能再挂着进行中的文案，否则界面自相矛盾
    assert "正在" not in (row.message or "")
    assert row.message.startswith("抓到 1 条")
    assert stub.detail_calls == []  # detail_fetch 关闭时不应碰浏览器
    with new_session() as session:
        state = session.query(SiteState).filter(SiteState.site == "job51").one_or_none()
    assert state is not None and state.logged_in is True


def test_detail_limit_zero_means_no_detail_fetch(client, monkeypatch) -> None:
    """用户显式填 0 = 只入库不补详情，不能被配置的默认值顶掉。"""

    records = [
        {"site_job_id": f"d{i}", "title": f"岗位{i}", "company": "乙公司", "salary_text": "20-30K", "jd_text": "短"}
        for i in range(3)
    ]
    run_id, stub = _run_with_stub(
        client, monkeypatch, records, {"pages": 1}, keyword="limit0", detail_fetch=True, detail_limit=0
    )
    assert stub.detail_calls == []
    row = _run(run_id)
    assert (row.status, row.stage) == ("succeeded", "done")
    assert "补全详情" not in (row.message or "")


def test_detail_limit_positive_enriches_and_reports_count(client, monkeypatch) -> None:
    records = [
        {"site_job_id": f"e{i}", "title": f"岗位{i}", "company": "丙公司", "salary_text": "20-30K", "jd_text": "短"}
        for i in range(3)
    ]
    run_id, stub = _run_with_stub(
        client, monkeypatch, records, {"pages": 1}, keyword="limit3", detail_fetch=True, detail_limit=3
    )
    assert len(stub.detail_calls) == 3
    row = _run(run_id)
    assert row.status == "succeeded"
    assert "补全详情 3 条" in (row.message or "")
    with new_session() as session:
        jobs = session.query(Job).filter(Job.company == "丙公司").all()
    assert all(j.has_detail for j in jobs)
