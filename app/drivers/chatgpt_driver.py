"""ChatGPT web adaptoru (chatgpt.com). Seciciler config/selectors.json icinde 'chatgpt' altindadir."""
from app.drivers.base_driver import BaseDomAgent


class ChatGPTDriver(BaseDomAgent):
    provider = "chatgpt"
