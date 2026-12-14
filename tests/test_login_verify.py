"""登录态复检（login.verify）。

真实事故：扫码窗口关掉后 boss 的所有接口都回 ``{"code":7,"message":"当前登录状态已失效"}``，
但界面仍然显示「已登录」——因为判定只看 cookie，而 boss 未登录时也会发 bst/boot。
Cookie 能证明扫过码，证明不了没失效，必须真的问站点一次。
"""

from __future__ import annotations

import asyncio

from boss_assistant.scraping.base import ConfiguredSite
from boss_assistant.scraping.registry import get_site_registry
from boss_assistant.sites import LoginVerify, SiteConfig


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
