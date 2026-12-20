"""命令行入口：``ai-work-assistant <子命令>``。

命令行与 Web 界面共用同一套服务层，行为完全一致：先查库、缺了才抓、
抓到就入库；改写永远走「零虚构」校验。这里只是给不给浏览器的人一个入口。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional

from sqlalchemy import select

from . import __version__
from .config import get_config
from .db import bootstrap
from .db.session import new_session


def _out(*lines: object) -> None:
    for line in lines:
        print(line)


def _fmt_job(row) -> str:
    salary = row.salary_text or (f"{row.salary_min}-{row.salary_max}" if row.salary_min else "面议")
    place = " · ".join(v for v in (row.city, row.district) if v) or "-"
    return f"#{row.id:<4} {row.title[:28]:<28} {row.company[:18]:<18} {salary:<12} {place:<12} {row.experience or '-'}"


def _resume_line(row) -> str:
    """事实库概览：条目数走 fact_index，与后端审计口径一致。"""

    from .resume import fact_index

    profile = row.profile or {}
    facts = fact_index(profile)
    return (
        f"事实 {len(facts)} 条（经历{len(profile.get('experiences') or [])}"
        f"/项目{len(profile.get('projects') or [])}/技能{len(profile.get('skills') or [])}）"
    )


# ---------------------------------------------------------------- 初始化与诊断


def cmd_init(args: argparse.Namespace) -> int:
    cfg = get_config()
    bootstrap(cfg)
    _out(
        "已初始化：",
        f"  配置目录  {cfg.root}",
        f"  数据目录  {cfg.data_dir}",
        f"  数据库    {cfg.db_path}",
        f"  站点配置  {cfg.sites_dir}",
        "  已写入内置 LLM provider 与提示词模板（幂等，可重复执行）",
    )
    return 0


def cmd_version(args: argparse.Namespace) -> int:
    _out(__version__)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = get_config()
    bootstrap(cfg)
    from .llm.store import list_providers
    from .sites import get_site_registry

    registry = get_site_registry(reload=True)
    _out(f"版本 {__version__}")
    _out(f"数据目录 {cfg.data_dir}（存在={cfg.data_dir.exists()}）")
    _out(f"数据库 {cfg.db_path}（存在={cfg.db_path.exists()}）")
    _out(f"浏览器 profile 目录 {cfg.browser_dir}")
    _out(f"导出目录 {cfg.export_dir}")
    _out(f"日志目录 {cfg.log_dir}")
    _out("")
    _out("站点：")
    errors = registry.errors
    for site in registry.all():
        mark = "启用" if site.enabled else "关闭"
        mode = "XHR" if site.search.responses else "DOM"
        if site.detail and site.detail.responses:
            mode += "+详情XHR"
        _out(f"  [{mark:^2}] {site.id:<8} {site.name:<8} 列表={mode:<10} 城市别名={len(site.cities)}")
    if errors:
        _out("站点配置错误：")
        for site_id, message in errors.items():
            _out(f"  ! {site_id}: {message}")
    with new_session() as session:
        providers = list_providers(session)
        default = next((p for p in providers if p.is_default and p.enabled), None)
        _out("")
        _out("LLM：")
        if not providers:
            _out("  （没有 provider，改写只能走本地兜底）")
        for provider in providers:
            flags = []
            if provider.is_default:
                flags.append("默认")
            if provider.is_fallback:
                flags.append("兜底")
            if not provider.enabled:
                flags.append("停用")
            _out(
                f"  #{provider.id:<3} {provider.name:<14} {provider.model:<22} 密钥={_key_state(provider):<18}"
                f"{'[' + ','.join(flags) + ']' if flags else ''}"
            )
        if default is None:
            _out("  ! 没有可用的默认 provider，请设置 is_default 或配置环境变量")
        _out("")
        _out(f"抓取参数：headless={cfg.scraping.headless} 页数={cfg.scraping.max_pages} "
             f"看门狗={cfg.scraping.site_timeout_s}s 并发浏览器={cfg.scraping.max_browsers} "
             f"缓存={cfg.scraping.cache_ttl_minutes}min")
        _out(f"改写参数：强制溯源={cfg.rewrite.require_fact_refs} temperature={cfg.rewrite.temperature}")
    return 0


# ---------------------------------------------------------------- 站点与登录


def _run_with_browser(func):
    """在同一个事件循环里跑完异步逻辑并关闭浏览器。

    Playwright 的子进程 transport 必须在启动它的那个 loop 中关闭，
    否则解释器退出时会刷一堆 ``I/O operation on closed pipe`` 噪声。
    """

    async def wrapper():
        from .scraping import get_adapters

        try:
            return await func()
        finally:
            try:
                await get_adapters().close_all()
            except Exception:  # noqa: BLE001 - 清理阶段不影响结论
                pass
            await asyncio.sleep(0.1)

    return asyncio.run(wrapper())


def cmd_sites(args: argparse.Namespace) -> int:
    from .sites import get_site_registry

    registry = get_site_registry(reload=True)
    for site in registry.all():
        _out(f"{site.id:<8} {site.name:<10} {'启用' if site.enabled else '关闭':<4} {site.search.url}")
        _out(f"         城市别名：{'、'.join(list(site.cities)[:12])}")
    for site_id, message in registry.errors.items():
        _out(f"! {site_id}: {message}")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    cfg = get_config()
    bootstrap(cfg)
    from .scraping import LoginRequired, ScrapeError, get_adapters

    adapters = get_adapters()
    try:
        wait = adapters.adapter(args.site).site.login.wait_seconds or 180
    except Exception:  # noqa: BLE001 - 站点 id 不存在时交给 run 里统一报错
        wait = 180
    _out(f"正在打开浏览器：请在窗口里用手机 App 扫码并确认登录，最多等待 {wait} 秒…")

    async def run() -> Optional[bool]:
        try:
            return await adapters.ensure_login(args.site)
        except (LoginRequired, ScrapeError) as exc:
            _out(f"登录失败：{exc}")
            return None
        except Exception as exc:  # noqa: BLE001 - 浏览器异常种类多，统一转成人话
            _out(f"登录异常：{type(exc).__name__}: {exc}")
            return None

    ok = _run_with_browser(run)
    if ok is None:
        return 1  # 原因已经打印，不再重复
    if not ok:
        # 扫码超时不是异常，ensure_login 只返回 False；这里若不吭声，
        # 命令就静默退出，跑的人只会盯着关掉的浏览器以为程序卡死了。
        _out(f"{args.site} 登录未完成：{wait} 秒内没有检测到有效登录态（扫码后还要在手机 App 里点确认）。")
        _out(f"重试：ai-work-assistant login {args.site}；查看当前登录态：ai-work-assistant check")
        return 1
    with new_session() as session:
        from .jobs.service import set_site_state
        from datetime import datetime, timezone

        set_site_state(session, args.site, logged_in=True, checked_at=datetime.now(timezone.utc), last_error="")
        session.commit()
    _out(f"{args.site} 登录态已保存到 {cfg.browser_dir}，后续抓取复用，不需要重复扫码")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = get_config()
    bootstrap(cfg)
    from .scraping import get_adapters

    adapters = get_adapters()

    async def run() -> int:
        code = 0
        for site in adapters.sites():
            if not site.enabled:
                continue
            try:
                logged_in = await adapters.check_login(site.id)
            except Exception as exc:  # noqa: BLE001
                _out(f"{site.id:<8} 检查失败：{exc}")
                code = 1
                continue
            _out(f"{site.id:<8} {'已登录' if logged_in else '未登录/已失效'}")
            code = 0 if logged_in else code or 1
        return code

    return _run_with_browser(run)


# ---------------------------------------------------------------- 抓取


def cmd_search(args: argparse.Namespace) -> int:
    from .jobs.service import enqueue_search

    cfg = get_config()
    bootstrap(cfg)
    sites = [s.strip() for s in (args.site or "").split(",") if s.strip()] or None
    with new_session() as session:
        runs = enqueue_search(
            session,
            keyword=args.keyword,
            city=args.city or "",
            sites=sites,
            pages=args.pages,
            detail_limit=args.detail_limit,
            force=args.force,
        )
        session.commit()
        ids = [run.id for run in runs]
    if not ids:
        _out("没有可抓取的站点（检查 config/sites/*.yaml 的 enabled）")
        return 1
    _out(f"已入队 {len(ids)} 个任务：{ids}")
    if not args.wait:
        _out("CLI 默认抓完即退；常驻抓取请起服务：ai-work-assistant serve")
        return 0
    return _run_with_browser(lambda: _drain(ids))


async def _drain(ids: list[int]) -> int:
    """在当前进程里把刚入队的任务跑完，并把阶段实时打出来。"""

    from .db.models import SearchRun
    from .jobs import get_search_worker

    worker = get_search_worker()
    worker.start()
    seen: dict[int, str] = {}
    try:
        while True:
            with new_session() as session:
                rows = list(session.scalars(select(SearchRun).where(SearchRun.id.in_(ids))).all())
                pending = [r for r in rows if r.status in ("queued", "running")]
                for row in rows:
                    line = f"  run#{row.id} {row.site:<6} {row.status:<9} {row.stage:<12} found={row.found} stored={row.stored}"
                    if seen.get(row.id) != line:
                        _out(line + (f"  {row.message}" if row.message else ""))
                        seen[row.id] = line
            if not pending:
                break
            await asyncio.sleep(2.0)
    finally:
        await worker.stop()
        from .scraping import get_adapters

        await get_adapters().close_all()
    with new_session() as session:
        failed = [row for row in session.scalars(select(SearchRun).where(SearchRun.id.in_(ids))).all() if row.status == "failed"]
    for row in failed:
        _out(f"! run#{row.id} 失败：{row.message}")
    return 1 if failed else 0


def cmd_jobs(args: argparse.Namespace) -> int:
    from .jobs.filter import JobFilter, apply_filter

    cfg = get_config()
    bootstrap(cfg)
    flt = JobFilter(
        keyword=args.keyword or "",
        sites=[s.strip() for s in (args.site or "").split(",") if s.strip()],
        cities=[c.strip() for c in (args.city or "").split(",") if c.strip()],
        include=[t.strip() for t in (args.include or "").split(",") if t.strip()],
        exclude=[t.strip() for t in (args.exclude or "").split(",") if t.strip()],
        salary_min_k=args.salary_min_k,
        salary_max_k=args.salary_max_k,
        experience_max_years=args.experience_max_years,
        has_jd=args.has_jd,
        favorite=args.favorite,
        sort=args.sort,
        limit=args.limit,
    )
    with new_session() as session:
        rows, total = apply_filter(session, flt)
    _out(f"命中 {total} 条，显示前 {len(rows)} 条：")
    for row in rows:
        _out("  " + _fmt_job(row))
    if not rows:
        _out("  （职位库为空或条件太严：先跑 ai-work-assistant search）")
    return 0


# ---------------------------------------------------------------- 简历


def cmd_resume_add(args: argparse.Namespace) -> int:
    from .resume import ingest_file, needs_confirmation

    cfg = get_config()
    bootstrap(cfg)
    target = Path(args.path)
    if not target.exists():
        _out(f"文件不存在：{target}")
        return 1
    if target.is_dir():
        files = sorted([*target.glob("*.pdf"), *target.glob("*.docx"), *target.glob("*.txt"), *target.glob("*.md")])
        if not files:
            _out("目录里没有 pdf/docx/txt/md 简历")
            return 1
    else:
        files = [target]

    async def run(paths: list[Path]) -> int:
        code = 0
        for path in paths:
            with new_session() as session:
                try:
                    row, meta = await ingest_file(session, path, name=args.name or path.stem, provider_id=args.provider)
                    session.commit()
                except Exception as exc:  # noqa: BLE001 - 解析失败要给出人话
                    session.rollback()
                    _out(f"! {path.name} 解析失败：{exc}")
                    code = 1
                    continue
                _out(f"#{row.id} {row.name}：{meta['chars']} 字，抽取器={meta['extractor']}，{_resume_line(row)}")
                hints = needs_confirmation(row.profile or {})
                if hints:
                    _out("  需确认：" + "；".join(hints))
        return code

    return asyncio.run(run(files))


def cmd_resume_paste(args: argparse.Namespace) -> int:
    from .resume import ingest_text, needs_confirmation

    cfg = get_config()
    bootstrap(cfg)
    text = Path(args.path).read_text(encoding="utf-8") if args.path else sys.stdin.read()
    if len(text.strip()) < 20:
        _out("内容太短（不足 20 字），无法解析出可用事实")
        return 1

    async def run() -> int:
        with new_session() as session:
            try:
                row, meta = await ingest_text(session, name=args.name or "粘贴简历", text=text, provider_id=args.provider)
                session.commit()
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                _out(f"解析失败：{exc}")
                return 1
        _out(f"#{row.id} {row.name}：{meta['chars']} 字，{_resume_line(row)}")
        hints = needs_confirmation(row.profile or {})
        if hints:
            _out("  需确认：" + "；".join(hints))
        return 0

    return asyncio.run(run())


def cmd_resume_list(args: argparse.Namespace) -> int:
    from .resume import list_resumes, needs_confirmation

    bootstrap(get_config())
    with new_session() as session:
        rows = list_resumes(session)
        if not rows:
            _out("（简历库为空：ai-work-assistant resume add <pdf/docx/txt/md>）")
        for row in rows:
            hints = needs_confirmation(row.profile or {})
            _out(
                f"#{row.id:<3} {row.name:<20} {'当前' if row.is_active else '    '} "
                f"{'已确认' if row.facts_confirmed else '待确认'} 来源={row.source_type:<6} {_resume_line(row)}"
                + (f"  待确认项 {len(hints)}" if hints else "")
            )
    return 0


def cmd_resume_use(args: argparse.Namespace) -> int:
    from .resume import activate

    bootstrap(get_config())
    with new_session() as session:
        row = activate(session, args.id)
        session.commit()
    if row is None:
        _out(f"简历 {args.id} 不存在")
        return 1
    _out(f"已把「{row.name}」设为当前简历")
    return 0


# ---------------------------------------------------------------- 改写


def cmd_rewrite(args: argparse.Namespace) -> int:
    from .resume import active_resume, get_resume, rewrite_resume

    cfg = get_config()
    bootstrap(cfg)
    if not args.resume:
        _out("用法：ai-work-assistant rewrite <简历ID> [职位ID] [--jd-file JD.txt]")
        return 1
    resume_id = int(args.resume[0])
    job_id = int(args.resume[1]) if len(args.resume) > 1 else None
    jd_text = Path(args.jd_file).read_text(encoding="utf-8") if args.jd_file else ""
    if job_id is None and not jd_text.strip():
        _out("请给出职位ID，或用 --jd-file 指定一段 JD 文本")
        return 1

    async def run() -> int:
        with new_session() as session:
            resume = get_resume(session, resume_id) or active_resume(session)
            if resume is None:
                _out("还没有简历，先执行 ai-work-assistant resume add <文件>")
                return 1
            try:
                row = await rewrite_resume(
                    session,
                    resume,
                    job_id=job_id,
                    jd_text=jd_text,
                    length=args.length,
                    provider_id=args.provider,
                    deep_check_enabled=not args.no_deep_check,
                )
                session.commit()
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                _out(f"改写失败：{exc}")
                return 1
            audit = row.audit or {}
            _out(f"改写记录 #{row.id}（{row.status}）→ {row.job_title}，Markdown {len(row.markdown or '')} 字")
            _out(f"  生成：{row.provider or '-'} · {row.model or '-'}｜提示词 {row.prompt_version or '-'}")
            _out(f"  引用事实 {len(audit.get('used_refs') or [])} 条，覆盖率 {audit.get('coverage')}%")
            _out(f"  拦截 {len(audit.get('blocked') or [])} 条无据内容，待确认 {len(audit.get('warnings') or [])} 条")
            for item in (audit.get("blocked") or [])[:8]:
                _out(f"    × [{item.get('where')}] {item.get('reason')}｜{item.get('text', '')[:60]}")
            for gap in (audit.get("gaps") or [])[:6]:
                _out(f"    · 缺口：{gap if isinstance(gap, str) else gap.get('label') or gap.get('requirement')}")
            if row.message:
                _out(f"  ! {row.message}")
            if args.format:
                from .resume.render import export_rewrite

                path = await export_rewrite(row, args.format, out_dir=cfg.export_dir, deliverable=True)
                _out(f"  导出 → {path}")
            return 0

    return asyncio.run(run())


def cmd_rewrites(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from .db.models import Rewrite

    bootstrap(get_config())
    with new_session() as session:
        rows = session.scalars(select(Rewrite).order_by(Rewrite.id.desc()).limit(args.limit)).all()
        if not rows:
            _out("（尚无改写记录：ai-work-assistant rewrite <简历ID> <职位ID>）")
        for row in rows:
            audit = row.audit or {}
            _out(
                f"#{row.id:<3} resume={row.resume_id} → {(row.job_title or '')[:24]:<24} "
                f"{row.status:<9} 拦截{len(audit.get('blocked') or []):<3} 覆盖率{audit.get('coverage', 0)}%  "
                f"{row.provider or '-'}｜{len(row.markdown or '')} 字"
            )
    return 0


# ---------------------------------------------------------------- LLM 配置


def cmd_llm(args: argparse.Namespace) -> int:
    from .llm.store import create_provider, list_providers, set_default, update_provider

    bootstrap(get_config())
    payload = {
        "name": args.name,
        "kind": args.kind,
        "model": args.model,
        "base_url": args.base_url or "",
        "api_key_env": args.api_key_env or "",
        "enabled": True,
        "is_fallback": args.fallback,
        "is_default": not args.no_default,
    }
    if args.api_key:
        payload["api_key"] = args.api_key
    with new_session() as session:
        existing = next((p for p in list_providers(session) if p.name == args.name), None)
        if existing is None:
            row = create_provider(session, payload)
            action = "新增"
        else:
            row = update_provider(session, existing.id, payload)
            action = "更新"
        if not args.no_default:
            set_default(session, row.id)
        session.commit()
        state = _key_state(row)
        _out(f"已{action} provider #{row.id} {row.name}（{row.kind} · {row.model} · {state}）")
        if state == "未配置":
            _out("  ! 既没有明文密钥也没有环境变量名，调用会失败；建议只用 --api-key-env，把密钥留在环境变量里")
    return 0


def _key_state(row) -> str:
    from .llm.store import resolve_api_key

    if resolve_api_key(row):
        return "已配置" if row.api_key else f"环境变量 {row.api_key_env}"
    return "环境变量 %s（当前为空）" % row.api_key_env if row.api_key_env else "未配置"


# ---------------------------------------------------------------- 服务


def cmd_serve(args: argparse.Namespace) -> int:
    cfg = get_config()
    bootstrap(cfg)
    from .api.app import run

    _out(f"控制台 http://{args.host}:{args.port}  （数据库 {cfg.db_path}）")
    run(host=args.host, port=args.port, reload=args.reload)
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    cfg = get_config()
    db_file = cfg.db_path
    if not args.yes:
        _out(f"这会删除数据库与导出文件：{db_file or cfg.db_url} / {cfg.export_dir}")
        _out("确认请加 --yes")
        return 1
    from .db import dispose
    from .scraping import get_adapters

    asyncio.run(get_adapters().close_all())
    dispose()
    if db_file is None:
        _out(f"当前数据库不是本地 SQLite 文件，请自行清理：{cfg.db_url}")
    else:
        for path in [db_file, *(Path(str(db_file) + s) for s in ("-wal", "-shm", "-journal"))]:
            if path.exists():
                path.unlink()
                _out(f"已删除 {path}")
    if cfg.export_dir.exists():
        for path in cfg.export_dir.glob("*"):
            if path.is_file():
                path.unlink()
        _out(f"已清空 {cfg.export_dir}")
    _out(f"浏览器 profile 与上传的简历原文件保留在 {cfg.browser_dir} / {cfg.upload_dir}")
    return 0


# ---------------------------------------------------------------- 参数表


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-work-assistant", description="招聘站点职位筛选 + 零虚构简历改写")
    parser.add_argument("--version", action="version", version=f"ai-work-assistant {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="建库、写默认 provider 与提示词")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("doctor", help="打印配置、站点、provider 与抓取参数，排查环境问题")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("sites", help="列出站点适配配置")
    p.set_defaults(func=cmd_sites)

    p = sub.add_parser("login", help="弹出浏览器扫码登录，profile 持久化")
    p.add_argument("site")
    p.set_defaults(func=cmd_login)

    p = sub.add_parser("check", help="检查各站点登录态")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("search", help="按关键词/城市入队抓取")
    p.add_argument("keyword")
    p.add_argument("-c", "--city", default="")
    p.add_argument("-s", "--site", default="", help="逗号分隔，如 boss,job51")
    p.add_argument("--pages", type=int, default=None)
    p.add_argument("--detail-limit", type=int, default=None)
    p.add_argument("--force", action="store_true", help="忽略本地缓存判定")
    p.add_argument("--wait", action="store_true", help="在本进程跑完并打印进度")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("jobs", help="按条件筛选职位库")
    p.add_argument("-k", "--keyword", default="")
    p.add_argument("-c", "--city", default="")
    p.add_argument("-s", "--site", default="")
    p.add_argument("--include", default="", help="必须命中的词，逗号分隔")
    p.add_argument("--exclude", default="", help="排除词，逗号分隔")
    p.add_argument("--salary-min-k", type=float, default=0)
    p.add_argument("--salary-max-k", type=float, default=0)
    p.add_argument("--experience-max-years", type=int, default=0)
    p.add_argument("--has-jd", dest="has_jd", action="store_true", default=False)
    p.add_argument("--favorite", dest="favorite", action="store_true", default=False)
    p.add_argument("--sort", default="updated", choices=["updated", "salary", "match", "title", "site", "seen"])
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_jobs)

    p = sub.add_parser("resume", help="简历库")
    resume = p.add_subparsers(dest="action", required=True)
    q = resume.add_parser("add", help="上传 pdf/docx/txt/md 简历并解析")
    q.add_argument("path")
    q.add_argument("--name", default="")
    q.add_argument("--provider", type=int, default=None)
    q.set_defaults(func=cmd_resume_add)
    q = resume.add_parser("paste", help="从文件或 stdin 读纯文本简历")
    q.add_argument("path", nargs="?", default="")
    q.add_argument("--name", default="")
    q.add_argument("--provider", type=int, default=None)
    q.set_defaults(func=cmd_resume_paste)
    q = resume.add_parser("list", help="列出简历")
    q.set_defaults(func=cmd_resume_list)
    q = resume.add_parser("use", help="设为当前简历")
    q.add_argument("id", type=int)
    q.set_defaults(func=cmd_resume_use)

    p = sub.add_parser("rewrite", help="按职位 JD 改写简历")
    p.add_argument("resume", nargs="*", default=[], help="<简历ID> [职位ID]")
    p.add_argument("--jd-file", default="", help="没有职位ID时，从该文本文件读 JD")
    p.add_argument("--length", default="one_page", choices=["one_page", "two_page", "compact"])
    p.add_argument("--provider", type=int, default=None)
    p.add_argument("--format", default="", choices=["", "md", "html", "docx", "pdf"])
    p.add_argument("--no-deep-check", action="store_true", help="跳过 LLM 事实复核")
    p.set_defaults(func=cmd_rewrite)

    p = sub.add_parser("rewrites", help="列出改写记录")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_rewrites)

    p = sub.add_parser("llm", help="新增/更新一个 LLM provider")
    p.add_argument("--name", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--kind", default="openai_compat", choices=["openai_compat", "anthropic", "ollama"])
    p.add_argument("--base-url", default="")
    p.add_argument("--api-key", default="", help="明文密钥（不推荐，会进 shell 历史）")
    p.add_argument("--api-key-env", default="", help="从环境变量读取密钥的名字")
    p.add_argument("--fallback", action="store_true")
    p.add_argument("--no-default", action="store_true", help="不设为默认")
    p.set_defaults(func=cmd_llm)

    p = sub.add_parser("serve", help="启动 Web 控制台与抓取队列")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--reload", action="store_true")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("reset", help="删除数据库与导出（需 --yes）")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_reset)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = get_config()
    # serve 的 host/port 允许命令行覆盖配置文件
    if args.command == "serve":
        args.host = args.host or cfg.server.host
        args.port = args.port or cfg.server.port
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        _out("\n已中断")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
