"""Gemini web adaptoru. Seciciler config/selectors.json -> "gemini" altindadir."""
from app.drivers.base_driver import BaseDomAgent


class GeminiDriver(BaseDomAgent):
    provider = "gemini"
