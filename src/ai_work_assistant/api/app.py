"""FastAPI 应用装配。

三件事在这里收口：
  1. 生命周期：建表 + 初始数据 → 应用数据库里的运行参数覆盖层 → 启动抓取 worker；
     退出时停 worker 并关闭所有浏览器实例，避免遗留 Chromium 进程。
  2. ``/api/*`` 全量留痕（ApiLogMiddleware）：方法、路径、查询串、JSON 入参、
     状态码、耗时、错误。multipart 正文不入日志，只记大小。
  3. 静态界面：``src/ai_work_assistant/web`` 直接挂载到 ``/``。
"""

from __future__ import annotations

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.staticfiles import StaticFiles

from .. import __version__
from ..config import get_config
from ..db import bootstrap
from ..db.session import new_session, session_scope
from .routes import ROUTERS

API_PREFIX = "/api"
_MAX_BODY_LOG = 64 * 1024
_SENSITIVE = {"api_key", "apikey", "authorization", "token", "secret", "password"}


def setup_logging() -> Path:
    cfg = get_config()
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.log_dir / "ai_work_assistant.log"
    root = logging.getLogger("ai_work_assistant")
    if not root.handlers:
        root.setLevel(getattr(logging, str(cfg.logging.level).upper(), logging.INFO))
        handler = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
        stream = logging.StreamHandler()
        stream.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        root.addHandler(stream)
    return path


def _mask(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: ("***" if str(k).lower() in _SENSITIVE else _mask(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v) for v in value[:50]]
    if isinstance(value, str) and len(value) > 800:
        return value[:800] + f"…(共 {len(value)} 字)"
    return value


class ApiLogMiddleware:
    """ASGI 层 tee 请求体，避免 ``await request.body()`` 把下游的流读空。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Callable[[], Awaitable[dict]], send: Callable[[dict], Awaitable[None]]) -> None:
        if scope.get("type") != "http" or not str(scope.get("path", "")).startswith(API_PREFIX):
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        overflow = False

        async def wrapped_receive() -> dict:
            nonlocal overflow
            message = await receive()
            if message.get("type") == "http.request" and message.get("body"):
                if sum(len(c) for c in chunks) + len(message["body"]) > _MAX_BODY_LOG:
                    overflow = True
                else:
                    chunks.append(message["body"])
            return message

        state = {"status": 0}

        async def wrapped_send(message: dict) -> None:
            if message.get("type") == "http.response.start" and not state["status"]:
                state["status"] = int(message.get("status", 0))
            await send(message)

        started = time.perf_counter()
        error = ""
        try:
            await self.app(scope, wrapped_receive, wrapped_send)
        except Exception as exc:  # noqa: BLE001 - 记录后原样抛出，交给上层处理
            error = f"{type(exc).__name__}: {exc}"
            state["status"] = state["status"] or 500
            raise
        finally:
            elapsed = int((time.perf_counter() - started) * 1000)
            headers = {k.decode(): v.decode() for k, v in scope.get("headers", []) if k.lower() in (b"content-type",)}
            self._write(scope, state["status"], elapsed, error, b"".join(chunks), overflow, headers)

    def _write(self, scope: dict, status: int, elapsed: int, error: str, body: bytes, overflow: bool, headers: dict) -> None:
        if not get_config().logging.api_log:
            return
        import json

        args: dict[str, Any] = {}
        ctype = (headers.get("content-type") or "").lower()
        if body:
            if "application/json" in ctype:
                try:
                    parsed = json.loads(body.decode("utf-8", "replace"))
                    args = _mask(parsed) if isinstance(parsed, (dict, list)) else {"raw": _mask(str(parsed))}
                except ValueError:
                    args = {"unparsed": f"{len(body)} 字节，非合法 JSON"}
            elif overflow:
                args = {"truncated": True}
            else:
                args = {"body_bytes": len(body), "content_type": ctype}
        elif overflow:
            args = {"body_bytes": _MAX_BODY_LOG, "truncated": True}

        query = (scope.get("query_string") or b"").decode("utf-8", "replace")
        client = scope.get("client") or ("", 0)
        try:
            with new_session() as session:
                from ..db.models import ApiLog

                session.add(
                    ApiLog(
                        method=str(scope.get("method", ""))[:8],
                        path=str(scope.get("path", ""))[:255],
                        query=query[:2000],
                        args=args if isinstance(args, dict) else {"value": args},
                        status=int(status or 0),
                        elapsed_ms=int(elapsed),
                        client=str(client[0])[:64],
                        error=error[:2000],
                    )
                )
                session.commit()
        except Exception:  # noqa: BLE001 - 日志写失败绝不影响业务响应
            logging.getLogger("ai_work_assistant").exception("写入 API 日志失败")


def create_app() -> FastAPI:
    cfg = get_config()
    setup_logging()

    async def lifespan(app: FastAPI):
        from ..jobs import get_search_worker

        bootstrap(cfg)
        with session_scope() as session:
            from .routes.system import apply_saved_overrides

            apply_saved_overrides(session)
        worker = get_search_worker()
        worker.start()
        logging.getLogger("ai_work_assistant").info("ai-work-assistant %s 已启动，抓取 worker 就绪", __version__)
        try:
            yield
        finally:
            await worker.stop()
            try:
                from ..scraping import get_adapters

                await get_adapters().close_all()
            except Exception:  # noqa: BLE001 - 关闭失败不影响进程退出
                logging.getLogger("ai_work_assistant").exception("关闭浏览器实例失败")

    app = FastAPI(
        title="ai-work-assistant",
        version=__version__,
        description="多站点职位聚合筛选 + 基于 JD 的零虚构简历改写",
        lifespan=lifespan,
    )
    app.add_middleware(ApiLogMiddleware)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):  # pragma: no cover
        return JSONResponse(
            status_code=422,
            content={"detail": {"error": "请求参数不符合约定", "items": [
                {"loc": ".".join(str(p) for p in (e.get("loc") or [])[1:]), "msg": e.get("msg", "")} for e in exc.errors()[:10]
            ]}},
        )

    for module in ROUTERS:
        app.include_router(module.router)

    # 必须先于挂载静态目录注册：根路径的 mount 会吃掉它之后注册的所有路由
    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    web_dir = Path(__file__).resolve().parent.parent / "web"
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    else:  # pragma: no cover - 安装包时缺失静态目录不应导致启动失败

        @app.get("/")
        def _missing_ui() -> Response:
            return JSONResponse({"detail": {"error": f"未找到界面目录：{web_dir}"}}, status_code=500)

    return app


app = create_app()


def run(host: str | None = None, port: int | None = None, reload: bool = False) -> None:
    import uvicorn

    cfg = get_config()
    uvicorn.run(
        "ai_work_assistant.api.app:app" if reload else app,
        host=host or cfg.server.host,
        port=port or cfg.server.port,
        reload=reload,
        log_level=cfg.logging.level.lower(),
    )
