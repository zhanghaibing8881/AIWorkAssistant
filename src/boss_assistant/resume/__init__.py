"""简历层：解析、事实库、改写、导出。"""

from .models import Profile, fact_index, needs_confirmation, profile_keywords, profile_to_text
from .parse import ParseError, ensure_ids, extract_text, profile_from_text
from .render import ExportError, export_rewrite, render_html, render_markdown, to_docx, to_pdf
from .rewrite import RewriteError, rewrite_resume, validate_result
from .store import (
    active_resume,
    activate,
    create_from_profile,
    create_resume,
    delete_resume,
    get_resume,
    ingest_file,
    ingest_text,
    list_resumes,
    resume_summary,
    save_upload,
    update_profile,
)

__all__ = [
    "Profile",
    "fact_index",
    "profile_keywords",
    "profile_to_text",
    "needs_confirmation",
    "ParseError",
    "extract_text",
    "ensure_ids",
    "profile_from_text",
    "ExportError",
    "render_markdown",
    "render_html",
    "to_docx",
    "to_pdf",
    "export_rewrite",
    "RewriteError",
    "rewrite_resume",
    "validate_result",
    "list_resumes",
    "get_resume",
    "active_resume",
    "create_resume",
    "update_profile",
    "delete_resume",
    "resume_summary",
    "save_upload",
    "ingest_file",
    "ingest_text",
]
