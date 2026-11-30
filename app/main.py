"""FastAPI giris noktasi: servis baglantisi, Host korumasi, token enjeksiyonu, statik sunum, WS komutlari."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import database
from app.browser.browser_manager import BrowserManager
from app.commands import CommandHandler, Services
from app.drivers.factory import create_driver, load_selectors
from app.engine.orchestrator import Orchestrator, load_config
from app.security import authenticate_websocket, check_host, generate_session_token
from app.websocket_manager import WebSocketManager

ROOT = Path(__file__).resolve().parent.parent
TOKEN_PLACEHOLDER = "__SESSION_TOKEN__"
MAX_WS_MESSAGE = 1_000_000
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self' ws://127.0.0.1:8080 ws://localhost:8080; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def create_app(
    db_path: str | Path | None = None,
    session_token: str | None = None,
    browser_manager: BrowserManager | None = None,
    driver_factory: Callable[[str, Any], Any] | None = None,
    config_dir: Path | None = None,
    launcher: Any = None,
) -> FastAPI:
    token = session_token or generate_session_token()
    ws_manager = WebSocketManager()
    cfg_dir = config_dir or ROOT / "config"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = await database.connect(db_path or ROOT / "data" / "warroom.db")
        app.state.db = db
        app.state.recovered = await database.recover_interrupted(db)
        providers_cfg = load_config(cfg_dir / "providers.json")
        selectors = load_selectors(cfg_dir / "selectors.json")
        factory = driver_factory or (lambda prov, page: create_driver(prov, page, selectors, providers_cfg))
        orch = Orchestrator(db, {}, config=providers_cfg, broadcast=ws_manager.broadcast)
        browser = browser_manager or BrowserManager()
        app.state.services = Services(db=db, orch=orch, browser=browser, driver_factory=factory,
                                   **({"launcher": launcher} if launcher else {}))
        app.state.handler = CommandHandler(app.state.services, ws_manager.broadcast)
        yield
        await orch.shutdown()
        await browser.close()
        await db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.token = token
    app.state.ws_manager = ws_manager

    @app.middleware("http")
    async def host_guard(request: Request, call_next):  # DNS rebinding korumasi
        if not check_host(request.headers.get("host")):
            return JSONResponse({"detail": "Gecersiz Host"}, status_code=400)
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = ROOT / "static" / "index.html"
        html = page.read_text(encoding="utf-8") if page.exists() else "<h1>AI War Room</h1>"
        # Token sorgu parametresinde degil, yalnizca Host dogrulanmis istegin sayfa govdesinde tasinir.
        return HTMLResponse(html.replace(TOKEN_PLACEHOLDER, token), headers={"Cache-Control": "no-store"})

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if not await authenticate_websocket(ws, token):
            return
        ws_manager.add(ws)
        tasks: set[asyncio.Task] = set()

        async def run_cmd(raw: str) -> None:
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            try:
                await ws.send_json(await app.state.handler.handle(msg))
            except Exception:
                pass  # istemci kopmus olabilir

        try:
            await ws.send_json({"event": "ready", "data": {}})
            while True:
                raw = await ws.receive_text()
                if len(raw) > MAX_WS_MESSAGE:
                    await ws.send_json({"id": None, "ok": False, "error": "mesaj cok buyuk"})
                    continue
                t = asyncio.create_task(run_cmd(raw))  # uzun komutlar (sekme taramasi) durdurmayi engellemesin
                tasks.add(t)
                t.add_done_callback(tasks.discard)
        except WebSocketDisconnect:
            pass
        finally:
            ws_manager.remove(ws)
            for t in tasks:
                t.cancel()

    static_dir = ROOT / "static"
    static_dir.mkdir(exist_ok=True)
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    return app


# Calistirma (baslat.bat): uvicorn app.main:app --host 127.0.0.1 --port 8080   (alternatif: --factory app.main:create_app)
app = create_app()
