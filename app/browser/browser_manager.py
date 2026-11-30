"""CDP baglanti yasam dongusu ve otomatik yeniden baglanma."""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Protocol

from app.browser.tab_discovery import TabInfo

CDP_URL = "http://127.0.0.1:9222"


class BrowserUnavailable(RuntimeError):
    pass


class BrowserHandle(Protocol):
    def is_connected(self) -> bool: ...
    async def tabs(self) -> list[TabInfo]: ...
    async def close(self) -> None: ...


Connector = Callable[[str], Awaitable[BrowserHandle]]


class PlaywrightHandle:
    def __init__(self, pw: Any, browser: Any) -> None:
        self._pw, self._browser = pw, browser

    def is_connected(self) -> bool:
        return self._browser.is_connected()

    async def tabs(self) -> list[TabInfo]:
        out: list[TabInfo] = []
        for ctx in self._browser.contexts:
            for page in ctx.pages:
                try:
                    out.append(TabInfo(url=page.url, title=await page.title(), page=page))
                except Exception:  # sekme tam o anda kapanmis olabilir
                    continue
        return out

    async def close(self) -> None:
        try:
            await self._pw.stop()
        except Exception:
            pass


async def playwright_connector(cdp_url: str) -> BrowserHandle:
    from playwright.async_api import async_playwright  # tembel import

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
    except Exception:
        await pw.stop()
        raise
    return PlaywrightHandle(pw, browser)


class BrowserManager:
    def __init__(
        self,
        cdp_url: str = CDP_URL,
        connector: Connector = playwright_connector,
        max_attempts: int = 5,
        base_delay: float = 1.0,
        max_delay: float = 15.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.cdp_url = cdp_url
        self._connector = connector
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self._handle: BrowserHandle | None = None
        self._lock = asyncio.Lock()
        self.reconnect_count = 0

    @property
    def connected(self) -> bool:
        return self._handle is not None and self._handle.is_connected()

    async def ensure_connected(self) -> BrowserHandle:
        """Bagli degilse ustel geri cekilmeyle yeniden baglanir; olmazsa BrowserUnavailable."""
        async with self._lock:
            if self.connected:
                return self._handle  # type: ignore[return-value]
            if self._handle is not None:
                await self._handle.close()
                self._handle = None
                self.reconnect_count += 1
            last: Exception | None = None
            for attempt in range(self.max_attempts):
                try:
                    self._handle = await self._connector(self.cdp_url)
                    return self._handle
                except Exception as exc:
                    last = exc
                    if attempt < self.max_attempts - 1:
                        await self._sleep(min(self.base_delay * (2 ** attempt), self.max_delay))
            raise BrowserUnavailable(
                f"CDP baglantisi kurulamadi ({self.cdp_url}); baslat.bat ile Chrome acik mi? son hata: {last!r}"
            )

    async def list_tabs(self) -> list[TabInfo]:
        handle = await self.ensure_connected()
        try:
            return await handle.tabs()
        except Exception:
            # baglanti arada kopmus olabilir: bir kez yeniden baglanip dene
            await handle.close()
            self._handle = None
            self.reconnect_count += 1
            return await (await self.ensure_connected()).tabs()

    async def close(self) -> None:
        if self._handle is not None:
            await self._handle.close()
            self._handle = None
