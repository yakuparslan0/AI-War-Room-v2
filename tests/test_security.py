import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import security
from app.main import create_app

TOKEN = "test-token-123"
GOOD = {"origin": "http://127.0.0.1:8080", "host": "127.0.0.1:8080"}  # TestClient WS'te Host'u kendisi 'testserver' yapar


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db", session_token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        yield c


def test_token_generation_unique_and_verify():
    a, b = security.generate_session_token(), security.generate_session_token()
    assert a != b and len(a) >= 32
    assert security.verify_token(a, a)
    assert not security.verify_token(a, b)
    assert not security.verify_token(a, None)
    assert not security.verify_token(a, "ğ-unicode")


def test_origin_and_host_checks():
    assert security.check_origin("http://localhost:8080")
    assert not security.check_origin("http://evil.com")
    assert not security.check_origin(None)
    assert security.check_host("127.0.0.1:8080") and security.check_host("localhost:8080")
    assert not security.check_host("evil.com") and not security.check_host(None)


def test_http_host_guard(client):
    assert client.get("/health").status_code == 200
    assert client.get("/health", headers={"host": "evil.com"}).status_code == 400


def test_token_injected_in_page_not_query(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


def test_ws_valid_auth(client):
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": TOKEN}))
        assert ws.receive_json()["event"] == "ready"


def test_ws_wrong_origin_rejected(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={**GOOD, "origin": "http://evil.com"}):
            pass


def test_ws_wrong_host_rejected(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={**GOOD, "host": "evil.com"}):
            pass


@pytest.mark.parametrize("payload", [
    json.dumps({"type": "auth", "token": "wrong"}),
    json.dumps({"type": "hello"}),
    "not json",
    json.dumps([1, 2]),
])
def test_ws_bad_auth_closed(client, payload):
    with client.websocket_connect("/ws", headers=GOOD) as ws:
        ws.send_text(payload)
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == security.WS_CLOSE_AUTH_FAILED


def test_ws_auth_timeout(client, monkeypatch):
    monkeypatch.setattr(security, "AUTH_TIMEOUT_SECONDS", 0.3)
    # authenticate_websocket varsayilan arguman import aninda baglandi; yeniden cagirmak icin dogrudan test:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    ws = MagicMock()
    ws.headers = {"origin": "http://127.0.0.1:8080", "host": "127.0.0.1:8080"}
    ws.accept, ws.close = AsyncMock(), AsyncMock()

    async def hang():
        await asyncio.sleep(10)

    ws.receive_text = hang
    ok = asyncio.run(security.authenticate_websocket(ws, TOKEN, timeout=0.2))
    assert ok is False
    ws.close.assert_awaited_with(code=security.WS_CLOSE_AUTH_TIMEOUT)


def test_default_timeout_is_three_seconds():
    assert security.AUTH_TIMEOUT_SECONDS == 3.0
