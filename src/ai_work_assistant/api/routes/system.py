"""系统接口：健康检查、运行参数、API 调用日志、统计概览。

运行参数保存在数据库 ``app_settings`` 里作为「覆盖层」，
``config/settings.yaml`` 仍然是基础配置，不会被程序改写（保留注释）。
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import delete, desc, func, select

from ...config import AppConfig, get_config
from ...db.models import ApiLog, AppSetting, Job, Resume, Rewrite, SearchRun
from ..deps import SessionDep, fail
from ...jobs import get_search_worker

router = APIRouter(prefix="/api/system", tags=["system"])

SETTINGS_KEY = "runtime_overrides"

# 允许在界面上改的白名单：分组 → 字段 → (类型, 范围, 中文名, 说明)。
# 字段名必须写死，既是为了挡住任意键写入，也是因为界面要显示中文而不是 site_timeout_s 这种代码名。
TUNABLE: dict[str, dict[str, tuple[type, Any, str, str]]] = {
    "scraping": {
        "headless": (bool, None, "无头模式", "关掉后能看到浏览器窗口，扫码和处理验证码时必须关"),
        "detail_fetch": (bool, None, "补抓详情页", "开启后为部分职位抓完整 JD，改写质量更高但更慢"),
        "max_pages": (int, (1, 20), "每次搜索翻页数", "翻得越多抓得越全，也越容易被站点风控"),
        "detail_limit": (int, (0, 60), "详情补抓条数", "单次搜索最多补抓多少条详情页"),
        "delay_min_ms": (int, (0, 60000), "请求间隔下限（毫秒）", "对站点友好，也是风控第一道防线"),
        "delay_max_ms": (int, (0, 120000), "请求间隔上限（毫秒）", "实际间隔在上下限之间随机"),
        "cache_ttl_minutes": (int, (0, 10080), "缓存有效期（分钟）", "该时间窗内命中库内数据就不再发起抓取"),
        "site_timeout_s": (int, (30, 1800), "单站点看门狗（秒）", "超时即判失败，绝不把队列钉死"),
        "max_browsers": (int, (1, 4), "同时最多浏览器数", "共享硬件资源，串行更稳"),
        "queue_recent_hours": (int, (1, 720), "近期失败统计窗口（小时）", "队列角标只提示这个窗口内的失败，累计数只作历史参考"),
        "nav_timeout_ms": (int, (5000, 180000), "页面导航超时（毫秒）", "打开一个页面最多等多久"),
        "response_timeout_ms": (int, (5000, 180000), "接口响应超时（毫秒）", "等待站点列表接口返回的最长时间"),
    },
    "rewrite": {
        "require_fact_refs": (bool, None, "强制事实溯源", "开启后简历里没有的依据一律不许写进改写结果，宁缺毋滥"),
        "temperature": (float, (0.0, 2.0), "改写温度", "越低越贴合原文，越高越灵活"),
        "max_jobs_per_batch": (int, (1, 20), "单批改写职位数", "一次交给模型处理的职位数量"),
    },
    "resume": {
        "max_upload_mb": (int, (1, 100), "简历上传上限（MB）", "超过即拒绝"),
    },
}


def _coerce(kind: type, value: Any) -> Any:
    if kind is bool:
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if kind is int:
        return int(value)
    if kind is float:
        return float(value)
    return value


def current_overrides(session) -> dict[str, Any]:
    row = session.get(AppSetting, SETTINGS_KEY)
    return dict((row.value or {}) if row else {})


def apply_overrides(cfg: AppConfig, data: dict[str, Any]) -> None:
    """把数据库覆盖层贴到内存配置上（启动时与保存时各调一次）。"""

    for group, fields in (data or {}).items():
        section = getattr(cfg, group, None)
        if section is None or not isinstance(fields, dict):
            continue
        for key, value in fields.items():
            if key not in TUNABLE.get(group, {}):
                continue
            try:
                setattr(section, key, _coerce(type(getattr(section, key)), value))
            except (TypeError, ValueError):
                continue


def apply_saved_overrides(session) -> dict[str, Any]:
    cfg = get_config()
    data = current_overrides(session)
    apply_overrides(cfg, data)
    return data


@router.get("/health")
def health() -> dict[str, Any]:
    cfg = get_config()
    from ... import __version__

    return {
        "ok": True,
        "version": __version__,
        "config_path": str(cfg.config_path) if cfg.config_path else "",
        "data_dir": str(cfg.data_dir),
        "sites_dir": str(cfg.sites_dir),
        "db_url": cfg.db_url,
    }


@router.get("/settings")
def get_settings(session: SessionDep) -> dict[str, Any]:
    cfg = get_config()
    return {
        "config": {
            "server": cfg.server.model_dump(),
            "scraping": cfg.scraping.model_dump(),
            "resume": {**cfg.resume.model_dump(), "allowed_ext": cfg.resume.allowed_ext},
            "rewrite": cfg.rewrite.model_dump(),
            "logging": cfg.logging.model_dump(),
            "paths": {
                "data_dir": str(cfg.data_dir),
                "sites_dir": str(cfg.sites_dir),
                "browser_dir": str(cfg.browser_dir),
                "upload_dir": str(cfg.upload_dir),
                "export_dir": str(cfg.export_dir),
                "log_dir": str(cfg.log_dir),
            },
        },
        "overrides": current_overrides(session),
        # 前端按「分组.字段」的扁平键渲染表单，元数据必须一次给全：
        # 只给范围的话界面既没有中文名也拿不到上下限。
        "tunable": {
            f"{group}.{key}": {
                "kind": spec[0].__name__,
                "min": spec[1][0] if spec[1] else None,
                "max": spec[1][1] if spec[1] else None,
                "label": spec[2],
                "help": spec[3],
            }
            for group, fields in TUNABLE.items()
            for key, spec in fields.items()
        },
        "config_errors": _site_errors(),
    }


def _site_errors() -> dict[str, str]:
    from ...sites import get_site_registry

    try:
        return get_site_registry().errors
    except Exception:  # noqa: BLE001 - 站点配置有问题时也不能让设置页打不开
        return {}


class SettingsPatch(BaseModel):
    scraping: dict[str, Any] = Field(default_factory=dict)
    rewrite: dict[str, Any] = Field(default_factory=dict)
    resume: dict[str, Any] = Field(default_factory=dict)


@router.patch("/settings")
def patch_settings(req: SettingsPatch, session: SessionDep) -> dict[str, Any]:
    cfg = get_config()
    stored = current_overrides(session)
    payload = req.model_dump(exclude_none=True)
    unknown: list[str] = []
    for group, fields in payload.items():
        if not isinstance(fields, dict):
            continue
        for key, value in fields.items():
            spec = TUNABLE.get(group, {}).get(key)
            if spec is None:
                unknown.append(f"{group}.{key}")
                continue
            try:
                typed = _coerce(spec[0], value)
            except (TypeError, ValueError):
                raise fail(400, f"{group}.{key} 取值不合法：{value!r}")
            if spec[1] is not None:
                low, high = spec[1]
                if not (low <= typed <= high):
                    raise fail(400, f"{group}.{key} 超出允许范围 {low}~{high}")
            section = getattr(cfg, group)
            setattr(section, key, typed)
            stored.setdefault(group, {})[key] = typed
    if unknown:
        raise fail(400, "以下参数不允许在界面修改：" + "、".join(unknown))
    row = session.get(AppSetting, SETTINGS_KEY)
    if row is None:
        row = AppSetting(key=SETTINGS_KEY, value=stored)
        session.add(row)
    else:
        row.value = stored
    session.commit()
    return {"config": {"scraping": cfg.scraping.model_dump(), "rewrite": cfg.rewrite.model_dump(), "resume": cfg.resume.model_dump()}, "overrides": stored}


@router.post("/settings/reset")
def reset_settings(session: SessionDep) -> dict[str, Any]:
    """清掉覆盖层，回到 settings.yaml 的取值（需重启进程才彻底重载）。"""

    row = session.get(AppSetting, SETTINGS_KEY)
    if row is not None:
        session.delete(row)
        session.commit()
    return {"cleared": True}


# ---------------- API 调用日志 ----------------
@router.get("/logs")
def api_logs(
    session: SessionDep,
    limit: int = 100,
    path: str = "",
    status: Optional[int] = None,
    errors_only: bool = False,
) -> dict[str, Any]:
    stmt = select(ApiLog).order_by(desc(ApiLog.id)).limit(max(1, min(limit, 1000)))
    if path:
        stmt = stmt.where(ApiLog.path.like(f"%{path}%"))
    if status:
        stmt = stmt.where(ApiLog.status == status)
    if errors_only:
        stmt = stmt.where(ApiLog.status >= 400)
    rows = list(session.scalars(stmt).all())
    total = session.scalar(select(func.count(ApiLog.id))) or 0
    failed = session.scalar(select(func.count(ApiLog.id)).where(ApiLog.status >= 400)) or 0
    return {
        "items": [
            {
                "id": r.id,
                "ts": r.ts.isoformat() if r.ts else None,
                "method": r.method,
                "path": r.path,
                "query": r.query,
                "args": r.args or {},
                "status": r.status,
                "elapsed_ms": r.elapsed_ms,
                "client": r.client,
                "error": r.error,
            }
            for r in rows
        ],
        "total": int(total),
        "failed": int(failed),
    }


@router.delete("/logs")
def clear_logs(session: SessionDep, keep_days: int = 0) -> dict[str, Any]:
    from datetime import datetime, timedelta, timezone

    stmt = delete(ApiLog)
    if keep_days > 0:
        stmt = stmt.where(ApiLog.ts < datetime.now(timezone.utc) - timedelta(days=keep_days))
    result = session.execute(stmt)
    session.commit()
    return {"deleted": int(result.rowcount or 0)}


# ---------------- 概览 ----------------
@router.get("/stats")
def stats(session: SessionDep) -> dict[str, Any]:
    worker = get_search_worker()
    task = worker._task
    counts = {
        "jobs": int(session.scalar(select(func.count(Job.id))) or 0),
        "jobs_with_jd": int(session.scalar(select(func.count(Job.id)).where(func.length(Job.jd_text) > 120)) or 0),
        "favorites": int(session.scalar(select(func.count(Job.id)).where(Job.favorite.is_(True))) or 0),
        "resumes": int(session.scalar(select(func.count(Resume.id))) or 0),
        "rewrites": int(session.scalar(select(func.count(Rewrite.id))) or 0),
        "runs_queued": int(session.scalar(select(func.count(SearchRun.id)).where(SearchRun.status == "queued")) or 0),
        "runs_running": int(session.scalar(select(func.count(SearchRun.id)).where(SearchRun.status == "running")) or 0),
        "api_logs": int(session.scalar(select(func.count(ApiLog.id))) or 0),
    }
    by_site = session.execute(select(Job.site, func.count(Job.id)).group_by(Job.site)).all()
    return {
        "counts": counts,
        "by_site": [{"site": s or "", "count": int(c)} for s, c in by_site],
        "worker": {"alive": bool(task is not None and not task.done()), "active_run": worker.active_run},
    }
