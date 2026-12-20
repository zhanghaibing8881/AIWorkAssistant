"""抓取层：浏览器、配置驱动适配器、字段映射。"""

from .base import ConfiguredSite, LoginRequired, RiskControl, ScrapeError
from .browser import BrowserError, BrowserManager, get_browser_manager
from .registry import SiteAdapters, get_adapters

__all__ = [
    "ConfiguredSite",
    "ScrapeError",
    "LoginRequired",
    "RiskControl",
    "BrowserError",
    "BrowserManager",
    "get_browser_manager",
    "SiteAdapters",
    "get_adapters",
]
