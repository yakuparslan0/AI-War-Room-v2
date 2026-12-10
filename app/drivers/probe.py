"""Playwright Page uzerinde PageProbe uygulamasi (gercek tarayici gerektirir; birim testi yok)."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any


_REPLY_JS = r"""
(sels) => {
  const vis = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  let users = [];
  for (const s of sels) {  // ONCELIK SIRALI: ilk eslesen secici (bg-user-message) yeter; .group/user-message mesaj basina 2 oge verir
    try { users = [...document.querySelectorAll(s)]; } catch (e) { users = []; }
    if (users.length) break;
  }
  if (!users.length) return { found: false, text: "", actions: false };
  users.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1);
  const u = users[users.length - 1];
  const isComposer = (el) => el.matches("form, textarea") || !!el.querySelector("form, textarea, [contenteditable='true']");
  const root = document.querySelector("main") || document.body;
  const parts = [];
  for (let n = u; n && n !== root && n !== document.body; n = n.parentElement) {
    for (let s = n.nextElementSibling; s; s = s.nextElementSibling) {
      if (/^(SCRIPT|STYLE)$/.test(s.tagName) || !vis(s) || isComposer(s)) continue;  // gorunmeyen oge innerText'te textContent doner
      parts.push(s);
    }
  }
  const sel = "button[aria-label='Kopyala'],button[aria-label='Sesli oku'],button[aria-label='Copy'],button[aria-label='Read aloud']";
  return {
    found: true,
    text: parts.map((p) => p.innerText || "").join("\n"),
    actions: parts.some((p) => [...p.querySelectorAll(sel)].some(vis)),
  };
}
"""


_BAD_SEND_LABEL = re.compile(r"sesli|voice|dikte|dictat|durdur|stop|ekle|attach", re.IGNORECASE)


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

    async def new_chat(self, url: str, timeout: float = 20.0) -> bool:
        """Sekmeyi yeni-sohbet sayfasina yonlendirir; giris kutusu gorunur olunca True."""
        await self.page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if await self.is_visible("input") and await self.count("user_message") == 0:
                return True
            await asyncio.sleep(0.4)
        return False

    async def count(self, key: str) -> int:
        best = 0
        for s in self._list(key):
            best = max(best, await self.page.locator(s).count())
        return best

    async def last_html(self, key: str) -> str | None:
        loc = await self._first(key)
        return await loc.last.inner_html() if loc else None

    async def last_text(self, key: str) -> str:
        """Fallback zinciri: sirayla her seciciyi dener, bos olmayan ilk SON dugumun innerText'ini dondurur."""
        for s in self._list(key):
            loc = self.page.locator(s)
            if await loc.count() > 0:
                txt = await loc.last.inner_text()
                if txt and txt.strip():
                    return txt
        return ""

    async def last_turn_text(self, turn_key: str, text_key: str) -> str:
        """Son donus (turn) icinde metin seciciler zincirini dener; hicbiri tutmazsa donusun tum innerText'i."""
        for t in self._list(turn_key):
            turns = self.page.locator(t)
            if await turns.count() == 0:
                continue
            last = turns.last
            for s in self._list(text_key):
                loc = last.locator(s)
                if await loc.count() > 0:
                    txt = await loc.last.inner_text()
                    if txt and txt.strip():
                        return txt
            txt = await last.inner_text()
            if txt and txt.strip():
                return txt
        return ""

    async def reply_after_last_user(self, user_key: str) -> dict:
        """DOM-bagimsiz okuma: son kullanici mesajindan SONRA gelen tum icerigin innerText'i (+ aksiyon cubugu gorunur mu)."""
        return await self.page.evaluate(_REPLY_JS, self._list(user_key))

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

    async def focus_input(self) -> bool:
        """Giris kutusuna acik click() + focus() (yeni sohbet sonrasi odak kaybi icin)."""
        loc = await self._first("input")
        if loc is None:
            return False
        await loc.first.click()
        await loc.first.focus()
        return True

    async def type_prompt(self, text: str) -> None:
        loc = await self._first("input")
        if loc is None:
            raise RuntimeError("giris kutusu secicisi eslesmedi (selectors.json'u guncelleyin)")
        await self.focus_input()
        await loc.first.fill(text)

    async def _send_target(self):
        """Etkin, gorunur ve 'sesli/durdur/ekle' OLMAYAN ilk gonder butonu (seciciler oncelik sirali; cok eslesmede en sagdaki = DOM'da sonuncu)."""
        for s in self._list("send_button"):
            loc = self.page.locator(s)
            n = await loc.count()
            for i in range(min(n, 8) - 1, -1, -1):
                el = loc.nth(i)
                label = (await el.get_attribute("aria-label")) or ""
                if _BAD_SEND_LABEL.search(label):
                    continue
                if await el.is_visible() and await el.is_enabled():
                    return el
        return None

    async def click_send(self, wait_enabled: float = 1.5) -> bool:
        """Once etkinlesmis gonder butonunu bekleyip tiklar; yoksa/disabled ise Enter, hala doluysa Control+Enter."""
        end = time.monotonic() + wait_enabled
        while True:
            target = await self._send_target()
            if target is not None:
                await target.click()
                return True
            if time.monotonic() >= end:
                break
            await asyncio.sleep(0.1)
        inp = await self._first("input")
        if inp is None:
            return False
        await inp.first.press("Enter")
        await asyncio.sleep(0.3)
        if (await self.input_text()).strip():  # Enter islemedi: Ctrl+Enter yedegi
            await inp.first.press("Control+Enter")
        return True
