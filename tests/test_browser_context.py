"""浏览器 context 复用与失效重建。

真实事故：扫码成功后人顺手把浏览器窗口关了，BrowserManager 却仍缓存着那个死
context，下一次搜索直接 ``TargetClosedError: Target page, context or browser has been
closed``，界面上表现为「明明已登录却搜不出东西」。persistent profile 里的 cookie 还在，
所以正确行为是丢掉死 entry 重新启动，而不是把错误抛给用户。
"""

from __future__ import annotations

import asyncio

from ai_work_assistant.scraping.browser import BrowserManager


class _FakeBrowser:
    def __init__(self, connected: bool) -> None:
        self._connected = connected

    def is_connected(self) -> bool:
        return self._connected


class _FakeContext:
    def __init__(self, *, closed: bool = False, connected: bool = True) -> None:
        self.closed = closed
        self.browser = _FakeBrowser(connected)
        self.close_calls = 0

    def is_closed(self) -> bool:
        return self.closed

    async def close(self) -> None:
        self.close_calls += 1
        self.closed = True


def test_alive_detects_closed_window_and_dead_process() -> None:
    assert BrowserManager._alive(_FakeContext()) is True
    assert BrowserManager._alive(_FakeContext(closed=True)) is False
    assert BrowserManager._alive(_FakeContext(connected=False)) is False

    class _Broken:
        def is_closed(self) -> bool:
            raise RuntimeError("驱动已经没了")

    assert BrowserManager._alive(_Broken()) is False


def test_dead_entry_is_replaced_instead_of_reused(monkeypatch) -> None:
    manager = BrowserManager()
    dead = _FakeContext(connected=False)
    manager._entries["boss"] = (object(), dead)
    fresh = _FakeContext()

    async def fake_launch(site_id: str, headless):  # noqa: ANN001
        assert site_id == "boss"
        manager._entries[site_id] = (object(), fresh)
        return fresh

    monkeypatch.setattr(manager, "_launch", fake_launch)

    async def scenario() -> None:
        got = await manager.context("boss")
        assert got is fresh, "死 context 必须重建，不能还给调用方"
        assert await manager.context("boss") is fresh  # 活的直接复用

    asyncio.run(scenario())
    assert dead.close_calls <= 1


def test_close_skips_already_closed_context() -> None:
    """已经关掉的窗口不该再等它 20 秒。"""

    manager = BrowserManager()
    dead = _FakeContext(closed=True)
    manager._entries["job51"] = (object(), dead)

    asyncio.run(manager.close("job51"))
    assert dead.close_calls == 0
    assert "job51" not in manager._entries
