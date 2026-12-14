from .models import (
    ApiLog,
    AppSetting,
    Base,
    Job,
    LlmProvider,
    PromptTemplate,
    Resume,
    Rewrite,
    SearchRun,
    SiteState,
    utcnow,
)
from .session import dispose, get_engine, get_session, init_engine, new_session, session_scope

__all__ = [
    "ApiLog",
    "AppSetting",
    "Base",
    "Job",
    "LlmProvider",
    "PromptTemplate",
    "Resume",
    "Rewrite",
    "SearchRun",
    "SiteState",
    "utcnow",
    "dispose",
    "get_engine",
    "get_session",
    "init_engine",
    "new_session",
    "session_scope",
    "bootstrap",
]


def bootstrap(cfg=None) -> None:
    """建表 + 写入初始 LLM provider 与提示词模板（幂等）。"""

    from ..config import get_config
    from .session import init_engine, session_scope
    from ..llm.store import seed_providers
    from ..llm.prompts import seed_templates

    cfg = cfg or get_config()
    init_engine(cfg)
    with session_scope() as session:
        seed_providers(session, cfg)
        seed_templates(session)
