"""Tarayicisiz test icin senaryolu sahte surucu."""
from __future__ import annotations

import asyncio
from typing import Callable

from app.drivers.base_driver import BaseWebAgent
from app.models import DriverResult, MessageStatus

Step = str | DriverResult | Callable[[str], "str | DriverResult"]


class MockWebDriver(BaseWebAgent):
    """`script` sirayla tuketilir; bitince son eleman tekrarlanir.

    Eleman: str (completed yanit), DriverResult veya prompt alan callable.
    """

    def __init__(self, provider: str, script: list[Step] | None = None, delay: float = 0.0,
                 chunks: list[str] | None = None):
        self.provider = provider
        self.script: list[Step] = list(script or [f"{provider} yaniti"])
        self.delay = delay
        self.chunks = chunks or []  # on_progress ile sirayla yayinlanan kismi metinler
        self.prompts: list[str] = []
        self.new_chats = 0
        self.active = 0
        self.max_active = 0

    async def new_chat(self) -> bool:
        self.new_chats += 1
        return True

    async def send_and_receive(self, prompt: str, timeout: float = 180.0, on_progress=None) -> DriverResult:
        self.prompts.append(prompt)
        if on_progress:
            for c in self.chunks:
                await on_progress(c)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            idx = min(len(self.prompts) - 1, len(self.script) - 1)
            step = self.script[idx]
            if callable(step):
                step = step(prompt)
            if isinstance(step, DriverResult):
                return step
            return DriverResult(status=MessageStatus.completed, text=step, latency_ms=1)
        finally:
            self.active -= 1
