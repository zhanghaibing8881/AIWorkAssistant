"""应用配置：YAML 文件 + 环境变量覆盖。

约定：
  * 配置文件默认 ``config/settings.yaml``，不存在则回落到 ``settings.example.yaml``，
    保证 clone 下来即可跑起来。
  * 环境变量前缀 ``AI_WORK_ASSISTANT_``，层级用 ``__`` 分隔，
    例如 ``AI_WORK_ASSISTANT_SCRAPING__HEADLESS=true``。
  * 所有相对路径按项目根目录解析，避免从不同工作目录启动时行为漂移。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, Field

ENV_PREFIX = "AI_WORK_ASSISTANT_"
CONFIG_FILENAME = "settings.yaml"
EXAMPLE_FILENAME = "settings.example.yaml"


def project_root() -> Path:
    """定位项目根：优先环境变量，其次向上找含 config/sites 的目录。"""

    override = os.environ.get(f"{ENV_PREFIX}ROOT")
    if override:
        return Path(override).expanduser().resolve()

    here = Path(__file__).resolve()
    for candidate in [Path.cwd(), *here.parents]:
        if (candidate / "config" / "sites").is_dir() or (candidate / "pyproject.toml").is_file():
            return candidate
    return Path.cwd()


def _resolve(value: str | Path, base: Path) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765


class PathsConfig(BaseModel):
    data_dir: Path = Path("./data")
    sites_dir: Path = Path("./config/sites")


class DatabaseConfig(BaseModel):
    url: str = ""
    echo_sql: bool = False


class ScrapingConfig(BaseModel):
    enabled: bool = True
    headless: bool = False
    browser: str = "chromium"
    profile_dir: str = ""
    nav_timeout_ms: int = 45000
    response_timeout_ms: int = 25000
    detail_fetch: bool = True
    detail_limit: int = 12
    max_pages: int = 3
    delay_min_ms: int = 1500
    delay_max_ms: int = 4000
    cache_ttl_minutes: int = 720
    site_timeout_s: int = 120
    max_browsers: int = 1
    # 队列接口「近期失败」的统计窗口：累计数只能证明历史，不能用来判断当下
    queue_recent_hours: int = 24
    # 抓不到数据时把截图与 HTML 落到 data/logs/debug，便于据此更新站点配置
    dump_on_failure: bool = True


class ResumeConfig(BaseModel):
    max_upload_mb: int = 20
    allowed_ext: list[str] = Field(default_factory=lambda: [".docx", ".pdf", ".md", ".markdown", ".txt"])


class RewriteConfig(BaseModel):
    temperature: float = 0.3
    max_jobs_per_batch: int = 5
    require_fact_refs: bool = True
    prompt_version: str = "v1"


class LoggingConfig(BaseModel):
    level: str = "INFO"
    api_log: bool = True
    dir: str = ""


class LlmProviderBootstrap(BaseModel):
    name: str
    kind: str = "openai_compat"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    model: str = ""
    temperature: float = 0.3
    max_tokens: int = 4096
    timeout_s: int = 180
    supports_json_mode: bool = True
    is_default: bool = False
    extra_headers: dict[str, str] = Field(default_factory=dict)


class LlmConfig(BaseModel):
    bootstrap: list[LlmProviderBootstrap] = Field(default_factory=list)


class AppConfig(BaseModel):
    """根配置。``root`` / ``*_abs`` 在加载后填充，供其它模块直接使用。"""

    root: Path = Field(default_factory=project_root)
    config_path: Optional[Path] = None

    server: ServerConfig = Field(default_factory=ServerConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    scraping: ScrapingConfig = Field(default_factory=ScrapingConfig)
    resume: ResumeConfig = Field(default_factory=ResumeConfig)
    rewrite: RewriteConfig = Field(default_factory=RewriteConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)

    # ---------- 派生路径 ----------
    @property
    def data_dir(self) -> Path:
        return _resolve(self.paths.data_dir, self.root)

    @property
    def sites_dir(self) -> Path:
        return _resolve(self.paths.sites_dir, self.root)

    @property
    def browser_dir(self) -> Path:
        base = Path(self.scraping.profile_dir) if self.scraping.profile_dir else self.data_dir / "browser"
        return _resolve(base, self.root)

    @property
    def upload_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def export_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def log_dir(self) -> Path:
        base = Path(self.logging.dir) if self.logging.dir else self.data_dir / "logs"
        return _resolve(base, self.root)

    @property
    def db_url(self) -> str:
        if self.database.url:
            return self.database.url
        return f"sqlite:///{(self.data_dir / 'ai_work_assistant.db').as_posix()}"

    @property
    def db_path(self) -> Optional[Path]:
        """SQLite 时返回数据库文件路径；其他后端返回 ``None``。"""

        url = str(self.db_url)
        if not url.startswith("sqlite"):
            return None
        raw = url.split(":///", 1)[-1]
        if not raw or raw == ":memory:":
            return None
        return _resolve(Path(raw), self.root)

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.browser_dir, self.upload_dir, self.export_dir, self.log_dir):
            Path(d).mkdir(parents=True, exist_ok=True)


# ---------- 加载 ----------

def _find_config_file(explicit: str | Path | None) -> Optional[Path]:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    env_path = os.environ.get(f"{ENV_PREFIX}CONFIG")
    if env_path and Path(env_path).is_file():
        return Path(env_path)
    root = project_root()
    for name in (CONFIG_FILENAME, EXAMPLE_FILENAME):
        p = root / "config" / name
        if p.is_file():
            return p
    return None


def _coerce(raw: str) -> Any:
    lowered = raw.strip().lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if lowered in {"null", "none", ""}:
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _apply_env_overrides(data: dict[str, Any]) -> dict[str, Any]:
    for key, value in os.environ.items():
        if not key.startswith(ENV_PREFIX) or "__" not in key:
            continue
        trail = key[len(ENV_PREFIX):].lower().split("__")
        if trail[0] in {"root", "config"}:
            continue
        node = data
        for part in trail[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                break
        else:
            node[trail[-1]] = _coerce(value)
    return data


def load_config(path: str | Path | None = None) -> AppConfig:
    cfg_file = _find_config_file(path)
    raw: dict[str, Any] = {}
    if cfg_file is not None:
        loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            raw = loaded
    raw = _apply_env_overrides(raw)
    raw.setdefault("root", str(project_root()))
    cfg = AppConfig.model_validate(raw)
    cfg.config_path = cfg_file
    cfg.ensure_dirs()
    return cfg


_singleton: Optional[AppConfig] = None


def get_config(reload: bool = False) -> AppConfig:
    global _singleton
    if _singleton is None or reload:
        _singleton = load_config()
    return _singleton
