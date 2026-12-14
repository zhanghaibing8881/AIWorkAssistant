"""Playwright 持久化浏览器管理。

要点
  * 每个站点一个独立的 user-data-dir（``<data_dir>/browser/<site_id>``），
    首次扫码登录后 cookie 落盘，后续直接复用，避免反复触发风控。
  * 同一个 user-data-dir 不能被两个 Chromium 同时打开，因此
    **每个站点一把 asyncio 锁**；跨站点再叠一个全局信号量限制并发，
    避免同时开多个浏览器把机器打满。
  * 所有等待都有硬超时，绝不让调用方无限死等。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

from ..config import AppConfig, get_config

# 注入到每个页面的初始脚本：抹掉最显眼的自动化指纹。
_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
window.chrome = window.chrome || { runtime: {} };
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh', 'en'] });
Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
"""

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class BrowserError(RuntimeError):
    pass


class BrowserManager:
    def __init__(self, cfg: Optional[AppConfig] = None) -> None:
        self.cfg = cfg or get_config()
        self._locks: dict[str, asyncio.Lock] = {}
        self._entries: dict[str, tuple[Any, Any]] = {}
        self._launch_lock = asyncio.Lock()
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._launch_timeout_s = max(30, int(self.cfg.scraping.nav_timeout_ms / 1000) + 15)

    # ---------- 基础 ----------
    def profile_path(self, site_id: str) -> Path:
        path = self.cfg.browser_dir / site_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def lock(self, site_id: str) -> asyncio.Lock:
        return self._locks.setdefault(site_id, asyncio.Lock())

    def _gate(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(max(1, self.cfg.scraping.max_browsers))
        return self._semaphore

    def is_open(self, site_id: str) -> bool:
        return site_id in self._entries

    # ---------- 生命周期 ----------
    async def context(self, site_id: str, *, headless: Optional[bool] = None) -> Any:
        """取得（必要时启动）该站点的持久化 context。调用方须已持有该站点锁。"""

        entry = self._entries.get(site_id)
        if entry is not None and not self._alive(entry[1]):
            # 扫码后人常常直接把浏览器窗口关掉：persistent profile 里凭证还在，
            # 但缓存的 context 已经死了，拿它 new_page 只会抛 TargetClosedError。
            await self.close(site_id)
            entry = None
        if entry is not None:
            return entry[1]

        async with self._launch_lock:
            entry = self._entries.get(site_id)
            if entry is not None and self._alive(entry[1]):
                return entry[1]
            if entry is not None:
                await self.close(site_id)
            async with self._gate():
                return await self._launch(site_id, headless)

    @staticmethod
    def _alive(context: Any) -> bool:
        """缓存的 context 是否还能用（窗口被关、进程被杀都算不可用）。"""

        try:
            if context.is_closed():
                return False
            browser = context.browser
            return bool(browser) and browser.is_connected()
        except Exception:
            return False

    async def _launch(self, site_id: str, headless: Optional[bool]) -> Any:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:  # pragma: no cover - 依赖缺失
            raise BrowserError("未安装 playwright，请执行: pip install playwright && playwright install chromium") from exc

        scraper = self.cfg.scraping
        want_headless = scraper.headless if headless is None else headless
        launcher_name = (scraper.browser or "chromium").lower()

        playwright = await asyncio.wait_for(async_playwright().start(), timeout=self._launch_timeout_s)
        try:
            launcher = getattr(playwright, launcher_name, None) or playwright.chromium
            context = await asyncio.wait_for(
                launcher.launch_persistent_context(
                    user_data_dir=str(self.profile_path(site_id)),
                    headless=want_headless,
                    viewport={"width": 1440, "height": 900},
                    locale=self.cfg_locale(site_id),
                    timezone_id="Asia/Shanghai",
                    user_agent=_DEFAULT_UA,
                    args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--no-default-browser-check"],
                ),
                timeout=self._launch_timeout_s,
            )
        except Exception:
            await playwright.stop()
            raise
        await context.add_init_script(_INIT_SCRIPT)
        context.set_default_timeout(scraper.nav_timeout_ms)
        context.set_default_navigation_timeout(scraper.nav_timeout_ms)
        self._entries[site_id] = (playwright, context)
        return context

    def cfg_locale(self, site_id: str) -> str:
        try:
            from ..sites import get_site_registry

            site = get_site_registry().get(site_id)
            return site.locale if site and site.locale else "zh-CN"
        except Exception:
            return "zh-CN"

    async def close(self, site_id: str) -> None:
        entry = self._entries.pop(site_id, None)
        if not entry:
            return
        playwright, context = entry
        try:
            if not context.is_closed():
                await asyncio.wait_for(context.close(), timeout=20)
        except Exception:
            pass
        try:
            await asyncio.wait_for(playwright.stop(), timeout=20)
        except Exception:
            pass

    async def close_all(self) -> None:
        for site_id in list(self._entries):
            await self.close(site_id)


_manager: Optional[BrowserManager] = None


def get_browser_manager(reload: bool = False) -> BrowserManager:
    global _manager
    if _manager is None or reload:
        _manager = BrowserManager()
    return _manager
