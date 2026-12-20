"""登录态复检（login.verify）。

真实事故：扫码窗口关掉后 boss 的所有接口都回 ``{"code":7,"message":"当前登录状态已失效"}``，
但界面仍然显示「已登录」——因为判定只看 cookie，而 boss 未登录时也会发 bst/boot。
Cookie 能证明扫过码，证明不了没失效，必须真的问站点一次。
"""

from __future__ import annotations

import asyncio

from ai_work_assistant.scraping.base import ConfiguredSite
from ai_work_assistant.scraping.registry import get_site_registry
from ai_work_assistant.sites import LoginVerify, SiteConfig


class _Response:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    async def json(self) -> object:
        return self._payload


class _Request:
    def __init__(self, payload: object = None, *, boom: bool = False) -> None:
        self.payload = payload
        self.boom = boom
        self.urls: list[str] = []

    async def get(self, url: str) -> _Response:
        self.urls.append(url)
        if self.boom:
            raise RuntimeError("连接被重置")
        return _Response(self.payload)


class _Context:
    def __init__(self, payload: object = None, *, boom: bool = False) -> None:
        self.request = _Request(payload, boom=boom)


def _site(verify: LoginVerify | None) -> SiteConfig:
    site = get_site_registry().require("boss").model_copy(deep=True)
    site.login.verify = verify
    return site


def test_boss_configures_a_session_probe() -> None:
    site = get_site_registry().require("boss")
    assert site.login.verify is not None
    assert "getUserInfo" in site.login.verify.url


def test_stale_cookie_session_is_not_reported_as_logged_in() -> None:
    adapter = ConfiguredSite(_site(LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")))
    assert asyncio.run(adapter._session_ok(_Context({"code": 7, "message": "当前登录状态已失效"}))) is False
    assert asyncio.run(adapter._session_ok(_Context({"code": 0, "zpData": {"name": "张三"}}))) is True


def test_probe_failure_never_counts_as_logged_in() -> None:
    """接口挂了/超时必须算「未确认」，不能因为拿不到值就默认已登录。"""

    adapter = ConfiguredSite(_site(LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")))
    assert asyncio.run(adapter._session_ok(_Context(boom=True))) is False
    assert asyncio.run(adapter._session_ok(_Context({"zpData": {}}))) is False


def test_probe_without_config_keeps_cookie_only_behaviour() -> None:
    adapter = ConfiguredSite(_site(None))
    assert asyncio.run(adapter._session_ok(_Context(boom=True))) is True


def test_probe_without_path_accepts_any_non_empty_payload() -> None:
    adapter = ConfiguredSite(_site(LoginVerify(url="https://www.zhipin.com/wapi/me")))
    assert asyncio.run(adapter._session_ok(_Context({"zpData": {"name": "张三"}}))) is True
    assert asyncio.run(adapter._session_ok(_Context({}))) is False


class _Page:
    def __init__(self) -> None:
        self.goto_urls: list[str] = []
        self.closed = False

    async def goto(self, url: str, **_: object) -> None:
        self.goto_urls.append(url)

    async def query_selector(self, _: str) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class _OpenContext:
    """带页面的 context 替身：任何 new_page 都被记下来，用来证明后台复检不会跳页面。"""

    def __init__(self, cookies: list[dict], payload: object = None) -> None:
        self._cookies = cookies
        self.request = _Request(payload)
        self.pages: list[_Page] = []
        self.opened = 0

    async def cookies(self, _: object) -> list[dict]:
        return self._cookies

    async def new_page(self) -> _Page:
        self.opened += 1
        page = _Page()
        self.pages.append(page)
        return page


class _Lock:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _Browser:
    def __init__(self, context: _OpenContext) -> None:
        self.context_obj = context

    def lock(self, _: str) -> _Lock:
        return _Lock()

    async def context(self, _: str, headless: bool = True) -> _OpenContext:
        return self.context_obj


def _adapter(context: _OpenContext, verify: LoginVerify | None) -> ConfiguredSite:
    site = _site(verify)
    return ConfiguredSite(site, browser=_Browser(context))  # type: ignore[arg-type]


def test_background_check_never_navigates_the_login_page() -> None:
    """真实事故：轮询复检时 check_login 新开一页跳 login.url，把用户正在扫的二维码刷掉，
    表现就是「登录界面一直闪烁、没法扫」。有 cookie 判据就必须只查 cookie 和会话接口。"""

    verify = LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")
    empty = _OpenContext([])
    assert asyncio.run(_adapter(empty, verify).check_login()) is False
    assert empty.opened == 0, "复检不该新建页面"

    stale = _OpenContext([{"name": "bst", "value": "x"}], {"code": 7})
    assert asyncio.run(_adapter(stale, verify).check_login()) is False
    assert stale.opened == 0

    good = _OpenContext([{"name": "bst", "value": "x"}], {"code": 0})
    assert asyncio.run(_adapter(good, verify).check_login()) is True
    assert good.opened == 0


def test_login_flow_reuses_the_open_tab_and_keeps_it_open() -> None:
    """新开一页会挤掉二维码，超时后关掉唯一一页会让窗口变空白——两种都是「闪一下就没」。"""

    verify = LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")
    context = _OpenContext([{"name": "bst", "value": "x"}], {"code": 0})
    existing = _Page()
    context.pages.append(existing)
    adapter = _adapter(context, verify)
    assert asyncio.run(adapter.ensure_login(timeout_s=30)) is True
    assert context.opened == 0, "已有标签页时必须复用"
    assert existing.closed is False, "登录成功后也不能关掉用户的页面"
    assert existing.goto_urls == [adapter.site.login.url]


def test_page_navigation_during_scan_does_not_kill_the_login_flow() -> None:
    """真实事故：扫码途中站点自己跳转，`Page.query_selector` 抛
    「Execution context was destroyed」，登录任务 5 秒就报「登录流程异常」终止，
    用户根本来不及扫。跳转必须被当作「这一轮没检测到」继续等。"""

    class _NavigatingPage(_Page):
        async def query_selector(self, _: str) -> None:
            raise RuntimeError("Execution context was destroyed, most likely because of a navigation")

    verify = LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")
    site = _site(verify)
    # 没有 cookie 判据的站点才会走 DOM 探测
    site.login.auth_cookies = []
    context = _OpenContext([])
    page = _NavigatingPage()
    context.pages.append(page)
    adapter = ConfiguredSite(site, browser=_Browser(context))  # type: ignore[arg-type]
    assert asyncio.run(adapter.ensure_login(timeout_s=1)) is False
    assert page.closed is False


def test_cookie_probe_skips_dom_reading_entirely() -> None:
    """配了 auth_cookies 就以 cookie + 会话接口为准，不做无谓的 DOM 读取（少一次跳转即少一次风险）。"""

    class _CountingPage(_Page):
        def __init__(self) -> None:
            super().__init__()
            self.probed = 0

        async def query_selector(self, sel: str) -> None:
            self.probed += 1
            return None

    verify = LoginVerify(url="https://www.zhipin.com/wapi/x", path="code", expect="0")
    context = _OpenContext([{"name": "boot", "value": "x"}], {"code": 0})
    page = _CountingPage()
    context.pages.append(page)
    adapter = _adapter(context, verify)
    assert asyncio.run(adapter.ensure_login(timeout_s=30)) is True
    assert page.probed == 0
