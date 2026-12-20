"""路由模块清单，由 ``app.create_app`` 统一注册。"""

from __future__ import annotations

from . import exports, jobs, llm, prompts, rewrites, resumes, sites, system

ROUTERS = [system, sites, jobs, resumes, rewrites, exports, llm, prompts]

__all__ = ["ROUTERS", "exports", "jobs", "llm", "prompts", "rewrites", "resumes", "sites", "system"]
