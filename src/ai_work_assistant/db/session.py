"""数据库会话与初始化。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from ..config import AppConfig, get_config
from .models import Base

_engine: Optional[Engine] = None
_session_factory: Optional[sessionmaker[Session]] = None


def _build_engine(cfg: AppConfig) -> Engine:
    url = cfg.db_url
    kwargs: dict[str, object] = {"echo": cfg.database.echo_sql, "future": True}
    if url.startswith("sqlite"):
        # 抓取与界面读写会并发，WAL + busy_timeout 避免 database is locked
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}

    def _set_sqlite_pragma(dbapi_conn, _record):  # pragma: no cover - 驱动回调
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        event.listen(engine, "connect", _set_sqlite_pragma)
    return engine


def init_engine(cfg: Optional[AppConfig] = None) -> Engine:
    global _engine, _session_factory
    if _engine is None:
        cfg = cfg or get_config()
        if str(cfg.db_url).startswith("sqlite"):
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
        _engine = _build_engine(cfg)
        Base.metadata.create_all(_engine)
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_engine() -> Engine:
    return init_engine()


@contextmanager
def session_scope() -> Iterator[Session]:
    init_engine()
    assert _session_factory is not None
    session = _session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI 依赖。"""

    with session_scope() as session:
        yield session


def new_session() -> Session:
    init_engine()
    assert _session_factory is not None
    return _session_factory()


def dispose() -> None:
    """释放引擎与连接池。

    删除数据库文件前必须先调用，否则 SQLite 文件句柄还被占用；
    测试里也用它在不同数据目录之间切换。
    """

    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
