"""API 依赖。"""

from __future__ import annotations

from typing import Annotated, Optional

from fastapi import Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..config import AppConfig, get_config
from ..db.session import get_session

SessionDep = Annotated[Session, Depends(get_session)]


def get_settings() -> AppConfig:
    """包一层，避免 ``get_config(reload=...)`` 的形参被 FastAPI 暴露成查询参数。"""

    return get_config()


ConfigDep = Annotated[AppConfig, Depends(get_settings)]


def job_id_path(job_id: int = Query(..., ge=1)) -> int:
    return job_id


def fail(status: int, message: str, **extra: object) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": message, **extra})


class NotFound(HTTPException):
    def __init__(self, what: str, ident: Optional[object] = None) -> None:
        super().__init__(status_code=404, detail={"error": f"{what}不存在{'' if ident is None else f'：{ident}'}"})
