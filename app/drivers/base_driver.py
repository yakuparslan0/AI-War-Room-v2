"""Soyut web ajan, DOM probe arayuzu, idempotent gonderim ve hizli yanit bitis kontrolu."""
from __future__ import annotations

import asyncio
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Protocol

from app.drivers.markdown import html_to_markdown
from app.models import DriverResult, MessageStatus

ProgressCb = Callable[[str], Awaitable[None]]
STALE_FLOOR_SECONDS = 2.5  # bayat 'loading' kisayolu icin metnin en az bu kadar sabit kalmasi gerekir


class BaseWebAgent(ABC):
    provider: str

    @abstractmethod
    async def send_and_receive(
        self, prompt: str, timeout: float = 180.0, on_progress: ProgressCb | None = None
    ) -> DriverResult:
        """Istemi gonder, yanit bitisini bekle, sonucu dondur.

        - Yeni kullanici balonu dogrulanamazsa status=send_uncertain (asla tekrar gonderilmez).
        - Yanit bos/olusmadiysa status=completion_uncertain; bos olmayan yanit tamamlanmis sayilir.
        - Kota uyarisi -> rate_limited=True; gonderim ONCESI CAPTCHA/oturum dusmesi -> blocked=True
          (tekrar denemek guvenli). Gonderim SONRASI engel -> completion_uncertain (tekrar gonderim yok).
        - on_progress: yanit akarken metin her degistiginde (en sik poll_interval'de) kismi Markdown ile cagrilir.
        """


class PageProbe(Protocol):
    """Sayfa ile tek konusma noktasi. Gercek: PlaywrightProbe; testlerde: sahte probe."""

    async def count(self, key: str) -> int: ...
    async def last_html(self, key: str) -> str | None: ...
    async def is_visible(self, key: str) -> bool: ...
    async def is_enabled(self, key: str) -> bool: ...
    async def input_text(self) -> str: ...
    async def notice_text(self) -> str: ...
    async def url(self) -> str: ...
    async def type_prompt(self, text: str) -> None: ...
    async def click_send(self) -> bool: ...


class BaseDomAgent(BaseWebAgent):
    """Ortak sohbet-arayuzu akisi; saglayiciya ozgu kisimlar selectors.json'da."""

    def __init__(
        self,
        probe: PageProbe,
        selectors: dict[str, Any],
        *,
        stable_seconds: float = 1.5,
        indicator_stuck_seconds: float = 4.5,
        stop_stuck_seconds: float = 30.0,
        min_meaningful_chars: int = 20,
        poll_interval: float = 0.5,
        send_verify_timeout: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.probe = probe
        self.sel = selectors
        self.stable_seconds = stable_seconds
        self.indicator_stuck_seconds = indicator_stuck_seconds
        self.stop_stuck_seconds = stop_stuck_seconds
        self.min_meaningful_chars = min_meaningful_chars
        self.poll_interval = poll_interval
        self.send_verify_timeout = send_verify_timeout
        self._clock = clock
        self._sleep = sleep

    # ---- engel / kota algilama (yalnizca bildirim alanlari ve CAPTCHA, govde metni DEGIL) ----
    @staticmethod
    def _match(patterns: list[str], text: str) -> str | None:
        low = text.lower()
        for p in patterns:
            if p.lower() in low:
                return p
        return None

    async def _check_rate_limit(self) -> str | None:
        notice = await self.probe.notice_text()
        return self._match(self.sel.get("rate_limit_text", []), notice) if notice else None

    async def _check_blocked(self) -> str | None:
        if await self.probe.is_visible("captcha"):
            return "captcha"
        url = (await self.probe.url()).lower()
        for pat in self.sel.get("blocked_url_patterns", []):
            if re.search(pat, url):
                return f"url:{pat}"
        notice = await self.probe.notice_text()
        return self._match(self.sel.get("blocked_text", []), notice) if notice else None

    def _res(self, status: MessageStatus, started: float, **kw: Any) -> DriverResult:
        return DriverResult(status=status, latency_ms=int((self._clock() - started) * 1000), **kw)

    # ---- ana akis ----
    async def send_and_receive(
        self, prompt: str, timeout: float = 180.0, on_progress: ProgressCb | None = None
    ) -> DriverResult:
        started = self._clock()
        deadline = started + timeout

        # 0) Gonderim oncesi engel/kota -> guvenle tekrar denenebilir
        if (why := await self._check_blocked()):
            return self._res(MessageStatus.failed, started, blocked=True, error_detail=f"blocked: {why}")
        if (why := await self._check_rate_limit()):
            return self._res(MessageStatus.failed, started, rate_limited=True, error_detail=f"rate_limit: {why}")

        # 1) Idempotency: gonderim oncesi anlik goruntu
        user0 = await self.probe.count("user_message")
        asst0 = await self.probe.count("assistant_message")

        # 2) Yaz + gonder (TEK sefer)
        try:
            await self.probe.type_prompt(prompt)
            sent = await self.probe.click_send()
        except Exception as exc:
            return self._res(MessageStatus.send_uncertain, started, error_detail=f"gonderim hatasi: {exc!r}")
        if not sent:
            return self._res(MessageStatus.send_uncertain, started, error_detail="gonder tetiklenemedi")

        # 3) Yeni kullanici baloncugu dogrulamasi; yoksa ASLA tekrar gonderme
        verify_until = min(deadline, started + self.send_verify_timeout)
        while await self.probe.count("user_message") <= user0:
            if self._clock() >= verify_until:
                return self._res(MessageStatus.send_uncertain, started,
                                 error_detail="yeni kullanici baloncugu dogrulanamadi")
            await self._sleep(self.poll_interval)

        # 4) Yanit bekle. Bitis olcutu: yeni asistan dugumu var + uretim gostergesi yok
        #    + TEMIZLENMIS METIN (Markdown) stable_seconds boyunca degismedi. Gonder butonuna bakilmaz.
        #    Sabitlik HAM HTML'e degil metne bakar: animasyon/durum ogeleri HTML'i surekli degistirir.
        last_md = ""
        stable_since = self._clock()
        while self._clock() < deadline:
            if (why := await self._check_rate_limit()):
                return self._res(MessageStatus.failed, started, rate_limited=True, text=last_md,
                                 error_detail=f"rate_limit: {why}")
            if (why := await self._check_blocked()):
                return self._res(MessageStatus.completion_uncertain, started, text=last_md,
                                 error_detail=f"gonderim sonrasi engel: {why}")

            if await self.probe.count("assistant_message") > asst0:
                md = html_to_markdown(await self.probe.last_html("assistant_message") or "")
                now = self._clock()
                if md != last_md:
                    last_md, stable_since = md, now
                    if md.strip() and on_progress:
                        try:
                            await on_progress(md)
                        except Exception:
                            pass  # canli yayin hatasi yanit okumayi bozmamali
                if md.strip():
                    stable_for = now - stable_since
                    stop_vis = await self.probe.is_visible("stop_button")
                    load_vis = await self.probe.is_visible("loading")
                    if not (stop_vis or load_vis) and stable_for >= self.stable_seconds:
                        return self._res(MessageStatus.completed, started, text=md)
                    if (stop_vis or load_vis) and len(md.strip()) >= self.min_meaningful_chars:
                        # 'loading' gostergeleri (aria-busy / data-is-streaming) yanit bittikten sonra takili kalabilir:
                        # DURDUR butonu YOKKEN yalniz loading varsa ve anlamli metin kisa sure sabitse tamam say.
                        if not stop_vis and stable_for >= max(self.indicator_stuck_seconds, STALE_FLOOR_SECONDS):
                            return self._res(MessageStatus.completed, started, text=md)
                        # Durdur butonu GORUNUYORSA uretim gercekten surebilir (uzun duraksama): eski guvenlik siniri.
                        if stop_vis and stable_for >= max(self.stop_stuck_seconds, self.stable_seconds):
                            return self._res(MessageStatus.completed, started, text=md,
                                             error_detail=f"durdur butonu {stable_for:.0f} sn gorunur kaldi; metin sabit, tamam sayildi")
            await self._sleep(self.poll_interval)

        # Sure doldu. Gercek bir yanit varsa bekletmeden tamam say; bos/yoksa belirsiz.
        if last_md.strip():
            return self._res(MessageStatus.completed, started, text=last_md,
                             error_detail=f"zaman asimi ({timeout:.0f}s): yanit alinan haliyle kabul edildi (eksik olabilir)")
        return self._res(MessageStatus.completion_uncertain, started, text="",
                         error_detail=f"zaman asimi ({timeout:.0f}s): yanit olusmadi veya bos")
