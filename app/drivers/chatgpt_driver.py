"""ChatGPT web adaptoru (chatgpt.com). Seciciler config/selectors.json icinde 'chatgpt' altindadir.

Yanit yakalama (v2.0.1): ChatGPT'de data-message-author-role / data-testid KALDIRILDI; sinif adlari ise kararsiz.
- Birincil yol (DOM-bagimsiz): son KULLANICI mesajindan (bg-user-message / .group/user-message) sonra gelen
  icerigin innerText'i okunur (probe.reply_after_last_user). Etiket/aksiyon satirlari ve 'X saniye dusundu' ayiklanir.
- Yedek yol: eski donus/asistan seciciler zinciri (eski DOM, testler).
- Bitis: durdur butonu yok + bitis sinyali (yanit altinda Kopyala/Sesli oku VEYA composer'da Sesli iletisimi baslat/Gonder)
  + metin 2.5 sn sabit -> tamam. Sinyal yoksa durdur-takildi siniri (30 sn) devreye girer.
- Alt bardaki 'Dusunme' mod butonu uretim gostergesi DEGILDIR; takili 'loading' gostergesi yok sayilir.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.drivers.base_driver import STALE_FLOOR_SECONDS, BaseDomAgent

MIN_DONE_CHARS = 15            # Durdur yokken bu kadar yanit metni = uretim bitti
SMART_STABLE_SECONDS = 3.0     # metin bu kadar sn tek karakter degismediyse (Durdur yokken) tamam
_THOUGHT_RE = re.compile(
    r"^\s*(?:thought for\s+[\w.\s]{1,20}?(?:seconds?|secs?|minutes?|mins?)"
    r"|[\w.\s]{1,20}?(?:saniye|dakika)\s+düşündü|düşündü[:\s]+[\w.\s]{1,20}?(?:saniye|dakika)"
    r"|thinking)\s*$", re.IGNORECASE)
# Yanitin basinda/sonunda gorunen arayuz etiketleri (aksiyon cubugu, dusunme yer tutucusu, uyari satiri)
_UI_LABELS = {
    "kopyala", "geri bildirim", "sesli oku", "paylaş", "iyi yanıt", "kötü yanıt", "yeniden oluştur", "düzenle",
    "daha fazla eylem", "düşünüyor", "düşünüyor…", "düşünüyor...", "düşünme", "yanıt oluşturuluyor",
    "copy", "good response", "bad response", "read aloud", "share", "regenerate", "edit", "more actions",
    "thinking", "thinking…", "thinking...", "switch model",
}
_UI_LINE_RE = re.compile(r"hata yapabilir|can make mistakes", re.IGNORECASE)


def _is_ui(line: str) -> bool:
    low = line.strip().lower()
    return not low or low in _UI_LABELS or bool(_UI_LINE_RE.search(low) and len(low) < 160)


def strip_thought_header(text: str) -> str:
    """Basta tek satirlik 'Thought for X seconds' / 'X saniye dusundu' basligini ayiklar."""
    lines = text.replace("\r\n", "\n").strip().split("\n")
    while lines and (not lines[0].strip() or _THOUGHT_RE.match(lines[0])):
        lines.pop(0)
    return "\n".join(lines).strip()


def clean_reply(text: str) -> str:
    """Bas ve sondaki arayuz etiketlerini (Kopyala, Sesli oku, Geri bildirim, Paylas...) ve dusunme basligini ayiklar."""
    lines = text.replace("\r\n", "\n").split("\n")
    changed = True
    while changed:
        changed = False
        while lines and (_is_ui(lines[0]) or _THOUGHT_RE.match(lines[0])):
            lines.pop(0); changed = True
        while lines and _is_ui(lines[-1]):
            lines.pop(); changed = True
    return "\n".join(lines).strip()


@dataclass(frozen=True)
class _Snap:
    count: int
    tail: str  # son yanitin metin ozeti (gonderim oncesi)
    copies: int = 0  # gonderim oncesi sayfadaki toplam 'Kopyala' butonu (onceki turlarin butonlari)


class ChatGPTDriver(BaseDomAgent):
    provider = "chatgpt"
    ignore_loading = True

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self._dom_free = False   # son okuma DOM-bagimsiz yoldan metin verdi mi
        self._actions = False    # yanit altinda Kopyala/Sesli oku gorunur mu
        self._copies0 = 0        # gonderim oncesi 'Kopyala' sayisi

    def _stable_needed(self) -> float:
        return max(self.stable_seconds, STALE_FLOOR_SECONDS, SMART_STABLE_SECONDS)

    async def _count(self) -> int:
        return max(await self.probe.count("assistant_message"), await self.probe.count("assistant_turn"))

    async def _read_dom_free(self) -> str:
        fn = getattr(self.probe, "reply_after_last_user", None)
        if fn is None:
            return ""
        try:
            r = await fn("user_message")
        except Exception:
            return ""
        if not r or not r.get("found"):
            return ""
        self._actions = bool(r.get("actions"))
        return clean_reply(r.get("text") or "")

    async def _text(self) -> str:
        txt = await self._read_dom_free()
        self._dom_free = bool(txt)
        if txt:
            return txt
        p: Any = self.probe
        if hasattr(p, "last_turn_text"):
            txt = await p.last_turn_text("assistant_turn", "assistant_text")
        if not txt.strip() and hasattr(p, "last_text"):
            txt = await p.last_text("assistant_text")
        return strip_thought_header(txt)

    async def _user_count(self) -> int:
        """Tek kullanici mesaji = 1 oge: once [class*='bg-user-message'] ('.group/user-message' mesaj basina 2 oge verir)."""
        n = await self.probe.count("user_bubble")
        return n if n else await self.probe.count("user_message")

    async def _snapshot(self) -> _Snap:
        self._copies0 = await self.probe.count("copy_button")
        self._actions = False
        return _Snap(await self._count(), (await self._text())[-300:], self._copies0)

    async def _has_new_reply(self, snap: _Snap) -> bool:
        if await self._count() > snap.count:
            return True
        text = await self._text()
        if not text:
            return False
        # Gonderim dogrulandi: son kullanici mesajindan sonraki metin zaten yenidir (DOM-bagimsiz yol);
        # yedek yolda yalniz gonderim oncesi ozetten farkliysa yeni say.
        return self._dom_free or text[-300:] != snap.tail

    async def _read_reply(self, snap: _Snap) -> str:
        txt = await self._text()
        return txt or await super()._read_reply(snap.count)

    async def _end_signal(self) -> bool:
        """Bu turun bitisi: kendi 'Kopyala' butonu eklendi (sayi >= onceki + 1), yanit altinda aksiyon cubugu gorunur
        veya composer'da 'Sesli iletisimi baslat' geri geldi. Onceki turlarin butonlari sinyal SAYILMAZ."""
        if self._actions or await self.probe.count("copy_button") >= self._copies0 + 1:
            return True
        return await self.probe.is_visible("composer_idle")

    async def _stop_visible(self) -> bool:
        """Uretim gostergesi YALNIZ Durdur butonudur (kesin sinyal); sinif/animasyon/bitis-sinyali yokluguna bakilmaz."""
        return await self.probe.is_visible("stop_button")

    async def _early_done(self, md: str, stable_for: float, stop_vis: bool) -> bool:
        """Durdur yok + >=15 karakter yanit: composer'da bitis sinyali (Sesli/Gonder/aksiyon cubugu) varsa anında bitti;
        yoksa metin 3 sn sabit kaldiysa bitti (baska hicbir secici beklenmez)."""
        if stop_vis or len(md.strip()) < MIN_DONE_CHARS:
            return False
        if await self._end_signal():
            return True
        return stable_for >= SMART_STABLE_SECONDS

    async def _final_text(self, snap: _Snap, last_md: str) -> str:
        """Zaman asiminda ekrandaki metni yeniden oku; son okunandan daha dolu ise onu kullan."""
        if not await self._has_new_reply(snap):  # eski turun metni kurtarilmaz
            return last_md
        txt = await self._read_reply(snap)
        return txt if len(txt.strip()) >= len(last_md.strip()) else last_md
