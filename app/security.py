"""Yerel guvenlik: SESSION_TOKEN, Origin/Host dogrulamasi, WS ilk-mesaj kimlik dogrulamasi."""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets

from fastapi import WebSocket

PORT = 8080
ALLOWED_ORIGINS = frozenset({f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"})
ALLOWED_HOSTS = frozenset({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})
AUTH_TIMEOUT_SECONDS = 3.0

# Close kodlari (4000+ uygulama ozel)
WS_CLOSE_POLICY = 1008
WS_CLOSE_AUTH_FAILED = 4401
WS_CLOSE_AUTH_TIMEOUT = 4408


def generate_session_token() -> str:
    """Bellekte tutulacak, her acilista yeni rastgele token."""
    return secrets.token_urlsafe(32)


def verify_token(expected: str, supplied: object) -> bool:
    if not isinstance(supplied, str):
        return False
    # Sabit zamanli karsilastirma; bytes ile ASCII disi girdide TypeError'i onler.
    return hmac.compare_digest(expected.encode(), supplied.encode())


def check_origin(origin: str | None) -> bool:
    return origin in ALLOWED_ORIGINS


def check_host(host: str | None) -> bool:
    return host is not None and host.lower() in ALLOWED_HOSTS


async def authenticate_websocket(
    ws: WebSocket, expected_token: str, timeout: float = AUTH_TIMEOUT_SECONDS
) -> bool:
    """Origin + Host dogrula, kabul et, 3 sn icinde ilk mesajla token iste.

    Beklenen ilk mesaj: {"type": "auth", "token": "<SESSION_TOKEN>"}
    Basarisizsa baglanti kapatilir ve False doner.
    """
    if not check_origin(ws.headers.get("origin")) or not check_host(ws.headers.get("host")):
        await ws.close(code=WS_CLOSE_POLICY)  # kabul edilmeden reddedilir (403)
        return False

    await ws.accept()
    try:
        raw = await asyncio.wait_for(ws.receive_text(), timeout=timeout)
    except asyncio.TimeoutError:
        await ws.close(code=WS_CLOSE_AUTH_TIMEOUT)
        return False
    except Exception:  # baglanti koptu / metin degil
        await _safe_close(ws, WS_CLOSE_AUTH_FAILED)
        return False

    try:
        msg = json.loads(raw)
        ok = isinstance(msg, dict) and msg.get("type") == "auth" and verify_token(
            expected_token, msg.get("token")
        )
    except (ValueError, TypeError):
        ok = False

    if not ok:
        await _safe_close(ws, WS_CLOSE_AUTH_FAILED)
        return False
    return True


async def _safe_close(ws: WebSocket, code: int) -> None:
    try:
        await ws.close(code=code)
    except Exception:
        pass
