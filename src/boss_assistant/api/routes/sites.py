"""站点相关接口：清单、登录态检查、扫码登录、城市与配置查看。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter
from sqlalchemy import func, select

from ...config import get_config
from ...db.models import Job, SearchRun, SiteState
from ...db.session import new_session
from ..deps import SessionDep, fail
from ...scraping import ScrapeError, get_adapters
from ...sites import get_site_registry

router = APIRouter(prefix="/api/sites", tags=["sites"])

# 扫码登录是长耗时的后台任务，这里只保存进程内的进度快照供前端轮询。
_login_state: dict[str, dict[str, Any]] = {}


def _state_row(session, site_id: str) -> dict[str, Any]:
    row = session.scalar(select(SiteState).where(SiteState.site == site_id))
    return {
        "logged_in": row.logged_in if row else None,
        "checked_at": row.checked_at.isoformat() if row and row.checked_at else None,
        "last_error": (row.last_error or "") if row else "",
        "note": (row.note or "") if row else "",
    }


def _queue(session, site_id: str) -> dict[str, int]:
    queued = session.scalar(
        select(func.count(SearchRun.id)).where(SearchRun.site == site_id, SearchRun.status == "queued")
    )
    running = session.scalar(
        select(func.count(SearchRun.id)).where(SearchRun.site == site_id, SearchRun.status == "running")
    )
    return {"queued": int(queued or 0), "running": int(running or 0)}


@router.get("")
def list_sites(session: SessionDep) -> dict[str, Any]:
    registry = get_site_registry()
    sites = []
    for site in registry.all(include_disabled=True):
        job_count = session.scalar(select(func.count(Job.id)).where(Job.site == site.id)) or 0
        sites.append(
            {
                "id": site.id,
                "name": site.name,
                "enabled": site.enabled,
                "homepage": site.homepage,
                "login_url": site.login.url or site.homepage,
                "auth_cookies": site.login.auth_cookies,
                "wait_seconds": site.login.wait_seconds,
                "has_detail": site.detail is not None,
                "cities": site.cities,
                "job_count": int(job_count),
                "queue": _queue(session, site.id),
                "state": _state_row(session, site.id),
                "login_task": _login_state.get(site.id, {}),
            }
        )
    return {
        "sites": sites,
        "config_errors": registry.errors,
        "scraping": get_config().scraping.model_dump(),
    }


@router.post("/reload")
def reload_sites() -> dict[str, Any]:
    """改完 config/sites/*.yaml 后免重启生效。"""

    registry = get_site_registry(reload=True)
    return {"sites": [s.id for s in registry.all()], "config_errors": registry.errors}


@router.post("/{site_id}/check")
async def check_login(site_id: str, session: SessionDep) -> dict[str, Any]:
    registry = get_site_registry()
    if registry.get(site_id) is None:
        raise fail(404, f"未注册的站点：{site_id}")
    try:
        logged_in = await get_adapters().check_login(site_id)
    except (ScrapeError, Exception) as exc:  # noqa: BLE001 - 需要把失败原因落库后回给界面
        _persist(site_id, logged_in=False, error=f"{type(exc).__name__}: {exc}" if not isinstance(exc, ScrapeError) else str(exc))
        raise fail(502, f"登录态检查失败：{exc}")
    _persist(site_id, logged_in=logged_in, error="")
    return {"site": site_id, "logged_in": logged_in}


@router.post("/{site_id}/login")
async def start_login(site_id: str, session: SessionDep) -> dict[str, Any]:
    """后台弹出有头浏览器供人工扫码，前端轮询本路由的 GET 看进度。"""

    registry = get_site_registry()
    site = registry.get(site_id)
    if site is None:
        raise fail(404, f"未注册的站点：{site_id}")
    current = _login_state.get(site_id, {})
    if current.get("running"):
        return {"site": site_id, **current, "already_running": True}

    _login_state[site_id] = {"running": True, "stage": "launching", "message": "正在启动浏览器…"}
    _persist(site_id, note="正在启动浏览器")
    asyncio.create_task(_run_login(site_id))
    return {
        "site": site_id,
        "running": True,
        "stage": "launching",
        "message": "正在启动浏览器…",
        "wait_seconds": site.login.wait_seconds,
    }


@router.get("/{site_id}/login")
def login_status(site_id: str) -> dict[str, Any]:
    return {"site": site_id, **_login_state.get(site_id, {"running": False, "stage": "idle", "message": ""})}


async def _run_login(site_id: str) -> None:
    try:
        _login_state[site_id] = {
            "running": True,
            "stage": "waiting",
            "message": "浏览器已打开，请完成扫码/登录；完成后等待自动检测，无需关闭窗口",
        }
        _persist(site_id, note="等待扫码登录")
        logged_in = await get_adapters().ensure_login(site_id)
        _login_state[site_id] = {
            "running": False,
            "stage": "done" if logged_in else "timeout",
            "message": "登录成功，凭证已保存到本地 profile" if logged_in else "未在限定时间内检测到登录态",
        }
        _persist(
            site_id,
            logged_in=logged_in,
            note=_login_state[site_id]["message"],
            error="" if logged_in else "登录超时",
        )
    except Exception as exc:  # noqa: BLE001 - 后台任务必须自己吞掉异常并留痕
        message = f"登录流程异常：{type(exc).__name__}: {exc}"
        reason = str(exc).splitlines()[0]
        if "TargetClosedError" in type(exc).__name__ or "has been closed" in reason:
            # 扫完码顺手关掉窗口是常态，不该报成「流程异常」：cookie 已经落在
            # persistent profile 里，复查一次登录态就能确认。
            message = "浏览器窗口已关闭；若刚才已完成扫码，请点「检查」确认登录态，否则重新点「登录」"
            _login_state[site_id] = {"running": False, "stage": "closed", "message": message}
            _persist(site_id, note=message, error="")
        else:
            _login_state[site_id] = {"running": False, "stage": "failed", "message": message}
            _persist(site_id, logged_in=False, note=message, error=message)


def _persist(site_id: str, **changes: Any) -> None:
    from ...jobs.service import set_site_state

    with new_session() as session:
        set_site_state(session, site_id, **changes)
        session.commit()


@router.get("/cities")
def cities(session: SessionDep) -> dict[str, Any]:
    """合并各站点支持的城市，同时给出该城市在库中的职位数，供前端下拉使用。"""

    counts = dict(
        session.execute(
            select(Job.city, func.count(Job.id)).where(Job.city != "").group_by(Job.city)
        ).all()
    )
    merged: dict[str, dict[str, Any]] = {}
    for site in get_site_registry().all(include_disabled=False):
        for name in site.cities:
            entry = merged.setdefault(name, {"name": name, "sites": [], "job_count": 0})
            entry["sites"].append(site.id)
            entry["job_count"] = int(counts.get(name, 0))
    for name, number in counts.items():
        if name not in merged:
            merged[name] = {"name": name, "sites": [], "job_count": int(number)}
    ordered = sorted(merged.values(), key=lambda x: (-x["job_count"], x["name"]))
    return {"cities": ordered}


@router.get("/{site_id}/config")
def site_config(site_id: str) -> dict[str, Any]:
    """界面「YAML」按钮要看的是配置文件本身：路径 + 原文，照着路径改完再点「重载站点配置」。"""

    registry = get_site_registry()
    site = registry.get(site_id)
    if site is None:
        raise fail(404, f"未注册的站点：{site_id}")
    path = registry.sites_dir / f"{site_id}.yaml"
    exists = path.is_file()
    return {
        "id": site.id,
        "path": str(path),
        "exists": exists,
        "yaml": path.read_text(encoding="utf-8") if exists else "",
        "config": site.raw,
    }
