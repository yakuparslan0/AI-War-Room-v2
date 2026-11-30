"""Sekme (Page) + yapilandirmadan gercek surucu uretir."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.drivers.base_driver import BaseDomAgent
from app.drivers.chatgpt_driver import ChatGPTDriver
from app.drivers.claude_driver import ClaudeDriver
from app.drivers.gemini_driver import GeminiDriver
from app.drivers.probe import PlaywrightProbe

_DRIVERS = {"gemini": GeminiDriver, "claude": ClaudeDriver, "chatgpt": ChatGPTDriver}


def load_selectors(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def create_driver(provider: str, page: Any, selectors: dict[str, Any], providers_cfg: dict[str, Any]) -> BaseDomAgent:
    cls = _DRIVERS.get(provider)
    if cls is None:
        raise ValueError(f"Surucu henuz yok: {provider}")
    defaults = providers_cfg.get("defaults", {})
    prov = providers_cfg.get("providers", {}).get(provider, {})

    def pick(key: str, fallback: float) -> float:
        return float(prov.get(key, defaults.get(key, fallback)))

    return cls(PlaywrightProbe(page, selectors[provider]), selectors[provider],
               stable_seconds=pick("stable_seconds", 1.5),
               indicator_stuck_seconds=pick("indicator_stuck_seconds", 4.5),
               stop_stuck_seconds=pick("stop_stuck_seconds", 30))
