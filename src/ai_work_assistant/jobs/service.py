"""职位服务：先查库、缺了才抓、抓到就入库。

设计
  * ``enqueue_search`` 只负责**入队**（写 SearchRun, status=queued），
    真正执行由后台 ``SearchWorker`` 串行消费；界面上「排队中」和「执行中」
    是两个不同的 stage，绝不混为一谈。
  * 执行时先做缓存判定：同一「站点+关键词+城市」在 ``cache_ttl_minutes`` 内
    已有足量结果就直接标记 ``cached=True``，不开浏览器。
  * 抓取结果按 ``(site, site_job_id)`` upsert，重复搜索只刷新 ``last_seen_at``。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import AppConfig, get_config
from ..db.models import Job, SearchRun, SiteState, utcnow
from ..db.session import new_session
from .salary import parse_salary

# 命中缓存所需的最少条数：太少说明上次抓取本身不完整，宁可重抓
MIN_CACHED_ROWS = 5

_TEXT_FIELDS = (
    "title",
    "company",
    "salary_text",
    "city",
    "district",
    "experience",
    "education",
    "brief",
    "jd_text",
    "url",
)


def _as_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value if v)
    return "" if value is None else str(value).strip()


def fingerprint(job: Job | dict[str, Any]) -> str:
    """职位去重指纹。允许传尚未落库的字段字典——站点没给稳定 id 时靠它兜底。"""

    def field(name: str) -> str:
        return _as_text(job[name] if isinstance(job, dict) else getattr(job, name, ""))

    base = f"{field('site')}|{field('site_job_id')}|{field('title')}|{field('company')}"
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _cache_hit(session: Session, site: str, keyword: str, city: str, ttl_minutes: int) -> tuple[bool, int]:
    since = datetime.now(timezone.utc) - timedelta(minutes=ttl_minutes)
    stmt = select(Job).where(Job.site == site, Job.last_seen_at >= since)
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(Job.title.like(like) | Job.brief.like(like) | Job.jd_text.like(like))
    if city:
        stmt = stmt.where(Job.city.like(f"%{city}%") | Job.district.like(f"%{city}%") | Job.title.like(f"%{city}%"))
    count = len(list(session.scalars(stmt.limit(MIN_CACHED_ROWS * 20)).all()))
    return count >= MIN_CACHED_ROWS, count


def upsert_jobs(session: Session, site: str, records: list[dict[str, Any]], *, source: str = "search") -> tuple[int, int]:
    """写入/刷新职位，返回 (总数, 新增数)。"""

    now = utcnow()
    created = 0
    for record in records:
        title = _as_text(record.get("title"))
        if not title:
            continue
        site_job_id = _as_text(record.get("site_job_id") or record.get("url"))
        url = _as_text(record.get("url"))
        company = _as_text(record.get("company"))[:255]
        # 站点没给稳定 id（手工粘贴、部分 DOM 适配）时以指纹充当 id，避免同一份 JD 反复入库
        fallback_id = fingerprint({"site": site, "site_job_id": "", "title": title, "company": company})
        job = session.scalar(select(Job).where(Job.site == site, Job.site_job_id == (site_job_id or fallback_id)))
        # url 为空时绝不能拿去匹配：否则整站没有链接的记录会全部命中同一行并互相覆盖
        if job is None and url:
            job = session.scalar(select(Job).where(Job.site == site, Job.url == url))
        salary = parse_salary(record.get("salary_text"))
        labels = record.get("labels")
        labels = [str(v) for v in labels] if isinstance(labels, (list, tuple)) else ([str(labels)] if labels else [])
        jd_text = _as_text(record.get("jd_text")) or _as_text(record.get("brief"))

        if job is None:
            job = Job(site=site, site_job_id=site_job_id or fallback_id)
            session.add(job)
            created += 1
        job.title = title[:255]
        job.company = company
        job.salary_text = _as_text(record.get("salary_text"))[:64]
        if salary.available:
            job.salary_min = salary.min_monthly
            job.salary_max = salary.max_monthly
            job.salary_period_months = salary.period_months
        job.city = _as_text(record.get("city"))[:64]
        job.district = _as_text(record.get("district"))[:64]
        job.experience = _as_text(record.get("experience"))[:64]
        job.education = _as_text(record.get("education"))[:64]
        job.labels = labels[:20]
        job.brief = _as_text(record.get("brief"))
        if jd_text and (not job.jd_text or len(jd_text) > len(job.jd_text)):
            job.jd_text = jd_text
        job.url = url[:512]
        raw = record.get("_raw") if isinstance(record.get("_raw"), dict) else {k: v for k, v in record.items() if not str(k).startswith("_")}
        job.raw = raw or job.raw or {}
        job.source = job.source or source
        job.has_detail = bool(job.jd_text and len(job.jd_text) > 120)
        job.fingerprint = fingerprint(job)
        job.last_seen_at = now
        job.updated_at = now
    session.flush()
    return len(records), created


def set_site_state(session: Session, site: str, **changes: Any) -> None:
    row = session.scalar(select(SiteState).where(SiteState.site == site))
    if row is None:
        row = SiteState(site=site)
        session.add(row)
    for key, value in changes.items():
        if hasattr(row, key):
            setattr(row, key, value)
    session.flush()


class SearchWorker:
    """串行消费抓取队列；一个站点抓完再抓下一个，避免并发风控。"""

    def __init__(self, cfg: Optional[AppConfig] = None) -> None:
        self.cfg = cfg or get_config()
        self._task: Optional[asyncio.Task[None]] = None
        self._wake = asyncio.Event()
        self._stopping = False
        self.active_run: Optional[int] = None

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._loop(), name="ai-work-assistant.search-worker")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    def notify(self) -> None:
        self._wake.set()

    # ---------- 队列 ----------
    async def _loop(self) -> None:
        logger = logging.getLogger("ai_work_assistant")
        try:
            self._recover_orphans()
        except Exception:
            logger.exception("回收中断的抓取任务失败，队列继续")
        while not self._stopping:
            try:
                run_id = self._next_queued()
            except Exception:
                logger.exception("读取抓取队列失败，3 秒后重试")
                run_id = None
            if run_id is None:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                await self._process(run_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 兜底：任何异常都不能让 worker 退出
                logger.exception("抓取任务 run=%s 异常", run_id)
                self._fail_quietly(run_id, f"{type(exc).__name__}: {exc}")

    def _fail_quietly(self, run_id: int, message: str, stage: str = "failed") -> None:
        """标记失败，且自身绝不再抛异常。

        以前这里用 ``_mark_failed`` 直接抛：标记失败这一步自己出错（时间戳时区不匹配），
        就会把整个 worker 协程带走，界面上一条「执行中」永久卡住、后面的全排队不动。
        """

        try:
            self._mark_failed(run_id, message, stage=stage)
        except Exception:
            logging.getLogger("ai_work_assistant").exception("标记抓取任务 run=%s 失败时再次出错", run_id)

    def _recover_orphans(self) -> None:
        """进程崩溃留下的 running 记录标成 failed，不让它们永远卡在「执行中」。"""

        with new_session() as session:
            rows = session.scalars(select(SearchRun).where(SearchRun.status == "running")).all()
            for row in rows:
                row.status = "failed"
                row.stage = "interrupted"
                row.message = "进程重启导致任务中断"
                row.finished_at = utcnow()
            session.commit()

    def _next_queued(self) -> Optional[int]:
        with new_session() as session:
            row = session.scalar(
                select(SearchRun).where(SearchRun.status == "queued").order_by(SearchRun.id.asc()).limit(1)
            )
            return row.id if row else None

    def _mark_failed(self, run_id: int, message: str, stage: str = "failed") -> None:
        with new_session() as session:
            row = session.get(SearchRun, run_id)
            if row is None:
                return
            row.status = "failed"
            row.stage = stage
            row.message = message[:2000]
            row.finished_at = utcnow()
            row.elapsed_ms = int((row.finished_at - row.started_at).total_seconds() * 1000) if row.started_at else 0
            set_site_state(session, row.site, last_error=message[:2000], checked_at=utcnow())
            session.commit()

    def _stage(self, run_id: int, stage: str, message: str = "") -> None:
        with new_session() as session:
            row = session.get(SearchRun, run_id)
            if row:
                row.stage = stage
                if message:
                    row.message = message[:2000]
                session.commit()

    async def _process(self, run_id: int) -> None:
        from ..scraping import LoginRequired, RiskControl, ScrapeError, get_adapters

        started = datetime.now(timezone.utc)
        with new_session() as session:
            run = session.get(SearchRun, run_id)
            if run is None or run.status != "queued":
                return
            run.status = "running"
            run.stage = "cache-check"
            run.started_at = started
            run.message = ""
            site, keyword, city = run.site, run.keyword, run.city
            params = dict(run.params or {})
            session.commit()
        self.active_run = run_id

        try:
            force = bool(params.get("force"))
            if not force:
                with new_session() as session:
                    hit, count = _cache_hit(session, site, keyword, city, self.cfg.scraping.cache_ttl_minutes)
                if hit:
                    with new_session() as session:
                        run = session.get(SearchRun, run_id)
                        run.status = "succeeded"
                        run.stage = "cached"
                        run.cached = True
                        run.found = count
                        run.stored = 0
                        run.message = f"命中本地缓存（{count} 条），未发起网络请求"
                        run.finished_at = utcnow()
                        run.elapsed_ms = 0
                        session.commit()
                    return

            pages = int(params.get("pages") or self.cfg.scraping.max_pages)
            self._stage(run_id, "fetching", "正在打开页面抓取列表…")
            adapters = get_adapters()
            try:
                records, stats = await adapters.search(site, keyword, city, pages)
            except asyncio.TimeoutError as exc:
                raise ScrapeError(f"抓取超时（看门狗 {self.cfg.scraping.site_timeout_s}s）") from exc

            if not records:
                # 一条都没抓到就是失败：多半是登录态失效或站点改版，需要人来处理。
                # 标成「完成」还顺手把站点记成已登录、清空错误，会把界面和排查方向全带偏。
                detail = "；".join(stats.get("warnings") or []) or "未抓到职位数据"
                with new_session() as session:
                    run = session.get(SearchRun, run_id)
                    run.pages = int(stats.get("pages") or 0)
                    run.found = 0
                    run.stored = 0
                    run.params = {**(run.params or {}), "stats": stats}
                    session.commit()
                self._mark_failed(run_id, detail, stage="empty")
                return

            with new_session() as session:
                found, created = upsert_jobs(session, site, records)
                run = session.get(SearchRun, run_id)
                run.pages = int(stats.get("pages") or 0)
                run.found = found
                run.stored = created
                run.params = {**(run.params or {}), "stats": stats}
                set_site_state(session, site, last_error="", checked_at=utcnow())
                session.commit()

            # detail_limit=0 是「只入库、不补详情」的显式意图，不能被默认值吞掉
            raw_limit = params.get("detail_limit")
            limit = int(self.cfg.scraping.detail_limit if raw_limit is None else raw_limit)
            enriched = 0
            if self.cfg.scraping.detail_fetch and records and limit > 0:
                enriched = await self._enrich_details(run_id, site, adapters, limit)

            with new_session() as session:
                run = session.get(SearchRun, run_id)
                run.status = "succeeded"
                run.stage = "done"
                run.finished_at = utcnow()
                run.elapsed_ms = int((run.finished_at - started).total_seconds() * 1000)
                # 收尾必须改写进度文案，否则界面上「完成」还挂着「正在补抓…」
                run.message = f"抓到 {found} 条，新增 {created} 条" + (f"，补全详情 {enriched} 条" if enriched else "")
                set_site_state(session, site, logged_in=True, checked_at=utcnow())
                session.commit()
        except (LoginRequired, RiskControl) as exc:
            with new_session() as session:
                set_site_state(session, site, logged_in=False, last_error=str(exc)[:2000], checked_at=utcnow())
                session.commit()
            self._fail_quietly(run_id, str(exc))
        finally:
            self.active_run = None

    async def _enrich_details(self, run_id: int, site: str, adapters: Any, limit: int) -> int:
        from ..scraping import ScrapeError

        self._stage(run_id, "detail", f"正在补抓前 {limit} 条职位详情…")
        with new_session() as session:
            rows = session.scalars(
                select(Job)
                .where(Job.site == site, func_is_short(Job))
                .order_by(Job.last_seen_at.desc(), Job.id.desc())
                .limit(limit)
            ).all()
            targets = [(r.id, r.site_job_id, r.url) for r in rows]
        if not targets:
            return 0

        enriched = 0
        for job_id, site_job_id, url in targets:
            try:
                # 单条详情也套硬超时：卡住会连带整条队列停摆
                detail = await asyncio.wait_for(
                    adapters.fetch_detail(site, {"site_job_id": site_job_id, "url": url}),
                    timeout=self.cfg.scraping.site_timeout_s,
                )
            except asyncio.TimeoutError:
                self._stage(run_id, "detail", f"详情抓取超时（>{self.cfg.scraping.site_timeout_s}s），跳过剩余")
                return enriched
            except ScrapeError as exc:
                self._stage(run_id, "detail", f"详情抓取中断：{exc}")
                return enriched
            except Exception as exc:
                detail = {"_error": str(exc)}
            if not detail or detail.get("_error"):
                continue
            with new_session() as session:
                job = session.get(Job, job_id)
                if job is None:
                    continue
                for key in ("jd_text", "company", "city", "experience", "education"):
                    value = detail.get(key)
                    if value and (not getattr(job, key) or key == "jd_text"):
                        setattr(job, key, _as_text(value))
                labels = detail.get("welfare") or detail.get("labels")
                if isinstance(labels, list) and labels:
                    job.labels = list(dict.fromkeys([*(job.labels or []), *[str(x) for x in labels]]))[:20]
                job.has_detail = True
                job.updated_at = utcnow()
                session.commit()
                enriched += 1
        return enriched


def func_is_short(job_cls: Any) -> Any:
    """只给「还没有像样 JD」的职位补详情。"""

    return or_(job_cls.jd_text.is_(None), func.length(job_cls.jd_text) < 120)


def enqueue_search(
    session: Session,
    *,
    keyword: str,
    city: str = "",
    sites: Optional[list[str]] = None,
    pages: Optional[int] = None,
    detail_limit: Optional[int] = None,
    force: bool = False,
) -> list[SearchRun]:
    from ..sites import get_site_registry

    registry = get_site_registry()
    cfg = get_config()
    targets = sites or [s.id for s in registry.all(include_disabled=False) if s.enabled]
    runs: list[SearchRun] = []
    for site_id in targets:
        site = registry.get(site_id)
        if site is None or not site.enabled:
            continue
        run = SearchRun(
            site=site_id,
            keyword=keyword,
            city=city,
            status="queued",
            stage="queued",
            params={
                "pages": pages or cfg.scraping.max_pages,
                # 0 表示显式不要补详情，只有 None 才回落到全局配置
                "detail_limit": cfg.scraping.detail_limit if detail_limit is None else detail_limit,
                "force": force,
            },
        )
        session.add(run)
        runs.append(run)
    session.flush()
    return runs


def list_runs(session: Session, limit: int = 30) -> list[dict[str, Any]]:
    rows = session.scalars(select(SearchRun).order_by(SearchRun.id.desc()).limit(limit)).all()
    return [_run_to_dict(r) for r in rows]


def _run_to_dict(row: SearchRun) -> dict[str, Any]:
    return {
        "id": row.id,
        "site": row.site,
        "keyword": row.keyword,
        "city": row.city,
        "status": row.status,
        "stage": row.stage,
        "stage_label": STAGE_LABELS.get(row.stage, row.stage),
        "message": row.message,
        "pages": row.pages,
        "found": row.found,
        "stored": row.stored,
        "cached": row.cached,
        "elapsed_ms": row.elapsed_ms,
        "queued": row.status == "queued",
        "params": row.params or {},
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


STAGE_LABELS = {
    "queued": "排队中",
    "cache-check": "检查本地缓存",
    "fetching": "抓取列表中",
    "detail": "补抓详情中",
    "storing": "入库中",
    "empty": "无数据",
    "cached": "命中缓存",
    "done": "完成",
    "failed": "失败",
    "interrupted": "已中断",
}


_worker: Optional[SearchWorker] = None


def get_search_worker() -> SearchWorker:
    global _worker
    if _worker is None:
        _worker = SearchWorker()
    return _worker
