"""Playwright Page uzerinde PageProbe uygulamasi (gercek tarayici gerektirir; birim testi yok)."""
from __future__ import annotations

from typing import Any


class PlaywrightProbe:
    def __init__(self, page: Any, selectors: dict[str, Any]) -> None:
        self.page = page
        self.sel = selectors

    def _list(self, key: str) -> list[str]:
        return list(self.sel.get(key, []))

    async def _first(self, key: str):
        """Eslesen ilk seciciye (oncelik sirasiyla) ait locator; yoksa None."""
        for s in self._list(key):
            loc = self.page.locator(s)
            if await loc.count() > 0:
                return loc
        return None

    async def count(self, key: str) -> int:
        best = 0
        for s in self._list(key):
            best = max(best, await self.page.locator(s).count())
        return best

    async def last_html(self, key: str) -> str | None:
        loc = await self._first(key)
        return await loc.last.inner_html() if loc else None

    async def is_visible(self, key: str) -> bool:
        for s in self._list(key):
            loc = self.page.locator(s)
            if await loc.count() > 0 and await loc.first.is_visible():
                return True
        return False

    async def is_enabled(self, key: str) -> bool:
        loc = await self._first(key)
        return bool(loc and await loc.first.is_enabled())

    async def input_text(self) -> str:
        loc = await self._first("input")
        return (await loc.first.inner_text()) if loc else ""

    async def notice_text(self) -> str:
        parts = []
        for s in self._list("notice"):
            loc = self.page.locator(s)
            for i in range(min(await loc.count(), 5)):
                el = loc.nth(i)
                if await el.is_visible():
                    parts.append(await el.inner_text())
        return "\n".join(parts)

    async def url(self) -> str:
        return self.page.url

    async def type_prompt(self, text: str) -> None:
        loc = await self._first("input")
        if loc is None:
            raise RuntimeError("giris kutusu secicisi eslesmedi (selectors.json'u guncelleyin)")
        await loc.first.click()
        await loc.first.fill(text)

    async def click_send(self) -> bool:
        loc = await self._first("send_button")
        if loc is not None and await loc.first.is_enabled():
            await loc.first.click()
            return True
        inp = await self._first("input")
        if inp is None:
            return False
        await inp.first.press("Enter")
        return True
