"""简历文件解析 → 结构化事实库。

流程：``上传/读取文件 → 抽纯文本 → LLM 结构化抽取 → 补齐稳定 fact id → Profile``

只抽取原文里真实存在的信息；模型没把握的字段留空串，由界面提示用户补充，
而不是在后续改写阶段被凭空填满。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..llm.prompts import render
from ..llm.service import complete_json
from .models import Profile

_TEXT_INLINE_LIMIT = 200_000


class ParseError(RuntimeError):
    pass


def _docx_text(path: Path) -> str:
    from docx import Document  # python-docx

    doc = Document(str(path))
    lines: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _pdf_text(path: Path) -> str:
    import pdfplumber

    chunks: list[str] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            chunks.append(page.extract_text() or "")
    return "\n".join(chunks)


def extract_text(path: str | Path) -> tuple[str, str]:
    """返回 (纯文本, 使用的解析方式)。"""

    file = Path(path)
    if not file.is_file():
        raise ParseError(f"文件不存在：{file}")
    suffix = file.suffix.lower()
    if suffix == ".docx":
        return _docx_text(file), "docx"
    if suffix == ".pdf":
        return _pdf_text(file), "pdf"
    if suffix in {".md", ".markdown", ".txt", ".text"}:
        return file.read_text(encoding="utf-8", errors="ignore"), "text"
    if suffix == ".doc":
        raise ParseError("暂不支持老版 .doc，请另存为 .docx 后上传")
    raise ParseError(f"不支持的文件类型：{suffix}")


_ID_FIX_RE = re.compile(r"[^0-9A-Za-z\.\-]+")


def ensure_ids(profile: dict[str, Any]) -> dict[str, Any]:
    """补全/去重 fact id，保证 ``exp-1.b2`` 这类引用永远可解析。"""

    used: set[str] = set()

    def unique(base: str) -> str:
        candidate = base
        index = 2
        while candidate in used:
            candidate = f"{base}-{index}"
            index += 1
        used.add(candidate)
        return candidate

    prefixes = {
        "skills": "skill",
        "experiences": "exp",
        "projects": "proj",
        "education": "edu",
        "certificates": "cert",
        "awards": "award",
        "others": "other",
    }
    for section, prefix in prefixes.items():
        items = profile.get(section)
        if not isinstance(items, list):
            profile[section] = []
            continue
        for position, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            raw_id = _ID_FIX_RE.sub("-", str(item.get("id") or "")).strip("-")
            if raw_id and raw_id not in used:
                used.add(raw_id)
                item["id"] = raw_id
            else:
                item["id"] = unique(f"{prefix}-{position}")
            bullets = item.get("bullets")
            if not isinstance(bullets, list):
                item["bullets"] = []
                continue
            for b_position, bullet in enumerate(item["bullets"], start=1):
                if not isinstance(bullet, dict):
                    continue
                b_id = _ID_FIX_RE.sub("-", str(bullet.get("id") or "")).strip("-")
                if b_id and b_id not in used:
                    used.add(b_id)
                    bullet["id"] = b_id
                else:
                    bullet["id"] = unique(f"{item['id']}.b{b_position}")
                if not bullet.get("metrics"):
                    bullet["metrics"] = []
            if not isinstance(item.get("tech_stack"), list):
                item["tech_stack"] = []
    for section in ("basic", "summary"):
        if not isinstance(profile.get(section), dict):
            profile[section] = {}
    return profile


def looks_like_garbage(text: str, *, source: str = "file") -> Optional[str]:
    """内容明显不够解析时提前拦截，避免浪费一次 LLM 调用。"""

    stripped = (text or "").strip()
    if len(stripped) >= 60:
        return None
    if source == "text":
        return "粘贴的内容不足 60 字，请补充至少一段完整的工作经历或项目描述再解析"
    return "提取到的文本过短，可能是扫描件或图片型 PDF，建议改用可复制文字的 PDF/DOCX"


async def profile_from_text(
    session: Session,
    text: str,
    *,
    provider_id: Optional[int] = None,
    temperature: Optional[float] = None,
    source: str = "file",
) -> tuple[Profile, dict[str, Any], str]:
    """文本 → Profile，返回 (profile, meta, prompt_version)。"""

    warning = looks_like_garbage(text, source=source)
    if warning:
        raise ParseError(warning)
    system, user, version = render(session, "resume_extract", {"resume_text": text[:_TEXT_INLINE_LIMIT]})
    data, meta = await complete_json(session, system=system, user=user, provider_id=provider_id, temperature=temperature)
    if not isinstance(data, dict):
        raise ParseError("模型返回的不是 JSON 对象")
    profile = Profile.from_raw(ensure_ids(data))
    return profile, meta, version
