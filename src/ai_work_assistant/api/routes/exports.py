"""导出文件下载：只允许访问 data/exports 下的白名单后缀。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

from ...config import get_config
from ..deps import fail

router = APIRouter(prefix="/api/exports", tags=["exports"])

_MEDIA = {
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}

_SAFE = re.compile(r"^[\w\u4e00-\u9fff\-.]+\.(md|html|docx|pdf)$")


@router.get("/{name}")
def download(name: str) -> FileResponse:
    if not _SAFE.match(name) or ".." in name:
        raise fail(400, "非法文件名")
    cfg = get_config()
    out_dir = Path(cfg.export_dir).resolve()
    target = (out_dir / name).resolve()
    if target.parent != out_dir or not target.is_file():
        raise fail(404, f"文件不存在：{name}")
    return FileResponse(target, media_type=_MEDIA.get(target.suffix.lower(), "application/octet-stream"), filename=target.name)


@router.get("")
def list_exports(limit: int = 50) -> dict[str, object]:
    out_dir = Path(get_config().export_dir)
    if not out_dir.is_dir():
        return {"items": []}
    files = sorted((p for p in out_dir.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    return {
        "items": [
            {
                "name": p.name,
                "size": p.stat().st_size,
                "mtime": p.stat().st_mtime,
                "download": f"/api/exports/{p.name}",
            }
            for p in files[: max(1, min(limit, 500))]
        ]
    }
