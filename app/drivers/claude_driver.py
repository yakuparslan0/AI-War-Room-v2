"""Claude web adaptoru. Seciciler config/selectors.json -> "claude" altindadir."""
from app.drivers.base_driver import BaseDomAgent


class ClaudeDriver(BaseDomAgent):
    provider = "claude"
