"""站点适配器注册表 + 看门狗。

所有对外抓取入口都经过这里，统一做三件事：
  1. 单站点整体硬超时（``scraping.site_timeout_s``），超时即失败，不把队列钉死；
  2. 异常归一化为 ``ScrapeError / LoginRequired / RiskControl``，界面能给出人话；
  3. 复用同一个 ``ConfiguredSite`` 实例，从而复用浏览器连接。
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from ..config import AppConfig, get_config
from ..sites import SiteConfig, get_site_registry
from .base import ConfiguredSite, LoginRequired, RiskControl, ScrapeError
from .browser import get_browser_manager


class SiteAdapters:
    def __init__(self, cfg: Optional[AppConfig] = None) -> None:
        self.cfg = cfg or get_config()
        self._adapters: dict[str, ConfiguredSite] = {}

    def adapter(self, site_id: str) -> ConfiguredSite:
        existing = self._adapters.get(site_id)
        if existing is not None:
            return existing
        site = get_site_registry().require(site_id)
        adapter = ConfiguredSite(site, self.cfg, get_browser_manager())
        self._adapters[site_id] = adapter
        return adapter

    def sites(self, include_disabled: bool = False) -> list[SiteConfig]:
        return get_site_registry().all(include_disabled=include_disabled)

    async def search(self, site_id: str, keyword: str, city: str, pages: Optional[int] = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        adapter = self.adapter(site_id)
        limit = pages or self.cfg.scraping.max_pages
        try:
            return await asyncio.wait_for(
                adapter.search(keyword, city, limit), timeout=self.cfg.scraping.site_timeout_s
            )
        except asyncio.TimeoutError as exc:
            raise ScrapeError(
                f"{adapter.site.name} 抓取超过 {self.cfg.scraping.site_timeout_s}s 看门狗上限，已中止"
            ) from exc

    async def fetch_detail(self, site_id: str, job: dict[str, Any]) -> dict[str, Any]:
        adapter = self.adapter(site_id)
        try:
            return await asyncio.wait_for(
                adapter.fetch_detail(job), timeout=max(30, self.cfg.scraping.site_timeout_s // 2)
            )
        except asyncio.TimeoutError:
            return {"_error": "详情抓取超时，已跳过"}

    async def check_login(self, site_id: str) -> bool:
        adapter = self.adapter(site_id)
        try:
            return await asyncio.wait_for(adapter.check_login(), timeout=self.cfg.scraping.site_timeout_s)
        except asyncio.TimeoutError:
            raise ScrapeError(f"{adapter.site.name} 登录态检查超时")

    async def ensure_login(self, site_id: str) -> bool:
        adapter = self.adapter(site_id)
        return await adapter.ensure_login()

    async def close(self, site_id: str) -> None:
        adapter = self._adapters.get(site_id)
        if adapter:
            await adapter.close()

    async def close_all(self) -> None:
        await get_browser_manager().close_all()
        self._adapters.clear()


_adapters: Optional[SiteAdapters] = None


def get_adapters() -> SiteAdapters:
    global _adapters
    if _adapters is None:
        _adapters = SiteAdapters()
    return _adapters


__all__ = [
    "SiteAdapters",
    "get_adapters",
    "ConfiguredSite",
    "ScrapeError",
    "LoginRequired",
    "RiskControl",
]
