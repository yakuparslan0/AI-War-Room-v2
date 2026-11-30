"""WebSocket komut katmani: istemciden gelen {id, cmd, ...} mesajlarini isler."""
from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import aiosqlite

from app.browser.browser_manager import BrowserManager, BrowserUnavailable
from app.browser.tab_discovery import TabInfo, confirm_rebind, discover_and_update, domain_of
from app.drivers.base_driver import BaseWebAgent
from app.engine.exporter import build_markdown
from app.engine.orchestrator import MAX_ROUNDS, Orchestrator
from app.engine.roles import DEFAULT_ACTIVE, DEFAULT_ROLE_KEYS, ROLE_IDS, ROLE_TEMPLATES, template
from app.models import DecisionCategory, Provider, RunMode
from app.workspace import Launcher, WorkspaceError, run_launch, validate_workspace

PROVIDERS = ("gemini", "claude", "chatgpt")
MAX_TEXT = 200_000
ACTIVE_RUN_STATUSES = ("running", "paused", "waiting_for_user")
DriverFactory = Callable[[str, Any], BaseWebAgent]


class CommandError(Exception):
    pass


def _str(msg: dict, key: str, *, required: bool = True, max_len: int = MAX_TEXT, default: str = "") -> str:
    v = msg.get(key, None)
    if v is None:
        if required:
            raise CommandError(f"'{key}' gerekli")
        return default
    if not isinstance(v, str):
        raise CommandError(f"'{key}' metin olmali")
    if len(v) > max_len:
        raise CommandError(f"'{key}' cok uzun (en fazla {max_len})")
    return v


def _int(msg: dict, key: str) -> int:
    v = msg.get(key)
    if isinstance(v, bool) or not isinstance(v, int):
        raise CommandError(f"'{key}' tam sayi olmali")
    return v


def _provider(msg: dict) -> str:
    p = _str(msg, "provider")
    if p not in PROVIDERS:
        raise CommandError(f"gecersiz saglayici: {p}")
    return p


@dataclass
class Services:
    db: aiosqlite.Connection
    orch: Orchestrator
    browser: BrowserManager
    driver_factory: DriverFactory
    # room_id -> {tab_id: TabInfo}  (son taramanin adaylari; aday kimlikleri gecicidir)
    tab_cache: dict[int, dict[str, TabInfo]] = field(default_factory=dict)
    # (room_id, provider) -> Playwright Page
    pages: dict[tuple[int, str], Any] = field(default_factory=dict)
    launcher: Launcher = field(default_factory=Launcher)  # pencere/surec/pano islemleri (testlerde sahtesi)


class CommandHandler:
    def __init__(self, svc: Services, broadcast: Callable[[str, dict], Awaitable[None]]) -> None:
        self.s = svc
        self._broadcast = broadcast
        self._table: dict[str, Callable[[dict], Awaitable[Any]]] = {
            "list_rooms": self.list_rooms, "create_room": self.create_room, "get_room": self.get_room,
            "update_room_context": self.update_room_context,
            "discover_tabs": self.discover_tabs, "bind_tab": self.bind_tab, "confirm_rebind": self.bind_tab,
            "update_agent_role": self.update_agent_role,
            "start_run": self.start_run, "pause_run": self.pause_run, "stop_run": self.stop_run,
            "resume_run": self.resume_run, "interject": self.interject,
            "mark_decision": self.mark_decision, "export_markdown": self.export_markdown,
            "add_goal": self.add_goal, "delete_goal": self.delete_goal, "delete_room": self.delete_room,
            "pick_workspace": self.pick_workspace, "set_workspace": self.set_workspace,
            "launch_implementation": self.launch_implementation, "open_claude_terminal": self.open_claude_terminal,
        }

    async def handle(self, msg: Any) -> dict:
        """Her zaman {id, ok, data|error} dondurur; istisnalar disari sizmaz."""
        mid = msg.get("id") if isinstance(msg, dict) else None
        try:
            if not isinstance(msg, dict):
                raise CommandError("mesaj JSON nesnesi olmali")
            fn = self._table.get(msg.get("cmd"))
            if fn is None:
                raise CommandError(f"bilinmeyen komut: {msg.get('cmd')!r}")
            return {"id": mid, "ok": True, "data": await fn(msg)}
        except CommandError as exc:
            return {"id": mid, "ok": False, "error": str(exc)}
        except BrowserUnavailable as exc:
            return {"id": mid, "ok": False, "error": f"Tarayıcı bağlantısı yok: {exc}"}
        except Exception as exc:  # beklenmeyen: ayrintiyi istemciye sizdirma
            return {"id": mid, "ok": False, "error": f"Sunucu hatası ({type(exc).__name__})"}

    # ---------------- yardimcilar ----------------
    async def _rows(self, sql: str, *args: Any) -> list[dict]:
        cur = await self.s.db.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]

    async def _room(self, room_id: int) -> dict:
        rows = await self._rows("SELECT * FROM rooms WHERE id=?", room_id)
        if not rows:
            raise CommandError("oda bulunamadi")
        return rows[0]

    async def _active_run(self, room_id: int) -> dict | None:
        rows = await self._rows(
            f"SELECT * FROM runs WHERE room_id=? AND status IN ({','.join('?' * len(ACTIVE_RUN_STATUSES))}) "
            "ORDER BY started_at DESC, rowid DESC", room_id, *ACTIVE_RUN_STATUSES)
        for r in rows:
            if self.s.orch.is_active(r["id"]):
                return r
        return None

    def _check_run(self, run_id: str) -> str:
        if not self.s.orch.has_run(run_id):
            raise CommandError("calisma bulunamadi")
        if not self.s.orch.is_active(run_id):
            raise CommandError("calisma zaten bitti")
        return run_id

    # ---------------- odalar ----------------
    async def list_rooms(self, msg: dict) -> dict:
        return {"rooms": await self._rows("SELECT id, name, project_path, updated_at FROM rooms ORDER BY updated_at DESC, id DESC")}

    async def create_room(self, msg: dict) -> dict:
        name = _str(msg, "name", max_len=200).strip()
        if not name:
            raise CommandError("oda adi bos olamaz")
        ws = _str(msg, "workspace_path", required=False, max_len=500).strip()
        workspace = None
        if ws:
            try:
                workspace = str(validate_workspace(ws))
            except WorkspaceError as exc:
                raise CommandError(str(exc))
        legacy = _str(msg, "project_path", required=False, max_len=500) or None
        cur = await self.s.db.execute(
            "INSERT INTO rooms (name, project_path, workspace_path, shared_context) VALUES (?,?,?,?)",
            (name, workspace or legacy, workspace, _str(msg, "shared_context", required=False)))
        room_id = cur.lastrowid
        for i, p in enumerate(PROVIDERS):
            key = DEFAULT_ROLE_KEYS[p]
            await self.s.db.execute(
                "INSERT INTO room_agents (room_id, provider, role_name, turn_order, is_active, role_key) VALUES (?,?,?,?,?,?)",
                (room_id, p, template(key)["label"], i, DEFAULT_ACTIVE[p], key))
        await self.s.db.commit()
        return {"room_id": room_id}

    async def get_room(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        room = await self._room(room_id)
        return {
            "room": room,
            "agents": await self._rows("SELECT * FROM room_agents WHERE room_id=? ORDER BY turn_order, id", room_id),
            "role_templates": ROLE_TEMPLATES,
            "tabs": await self._rows("SELECT provider, tab_url, tab_title, status, last_seen_at FROM browser_tabs WHERE room_id=?", room_id),
            "messages": await self._rows(
                "SELECT id, run_id, room_id, round_number, sender_type, target_agent, raw_content, summary_content, "
                "status, error_detail, latency_ms, created_at, kind, meeting_summary, implementation_prompt "
                "FROM messages WHERE room_id=? ORDER BY created_at, rowid", room_id),
            "decisions": await self._rows("SELECT * FROM decisions WHERE room_id=? ORDER BY id", room_id),
            "active_run": await self._active_run(room_id),
        }

    async def delete_room(self, msg: dict) -> dict:
        """Odayi ve ona bagli TUM kayitlari (mesaj, karar/hedef, calisma, ajan, sekme) tek islemde siler.

        Alt tablolar acikca silinir (PRAGMA foreign_keys'e bagimli degil). Devam eden bir calisma varsa reddedilir.
        Diskteki proje klasorune ve .warroom_task.md dosyasina DOKUNULMAZ.
        """
        room_id = _int(msg, "room_id")
        room = await self._room(room_id)
        if await self._active_run(room_id):
            raise CommandError("Bu odada devam eden bir çalışma var; önce 'Durdur' ile durdurun, sonra silin")
        counts: dict[str, int] = {}
        try:
            for table in ("decisions", "messages", "runs", "room_agents", "browser_tabs"):
                cur = await self.s.db.execute(f"DELETE FROM {table} WHERE room_id=?", (room_id,))
                counts[table] = cur.rowcount
            await self.s.db.execute("DELETE FROM rooms WHERE id=?", (room_id,))
            await self.s.db.commit()
        except Exception:
            await self.s.db.rollback()
            raise
        self.s.tab_cache.pop(room_id, None)
        for key in [k for k in self.s.pages if k[0] == room_id]:
            self.s.pages.pop(key, None)
        self.s.orch.forget_room(room_id)
        await self._broadcast("room_deleted", {"room_id": room_id})
        return {"deleted": {"room_id": room_id, "name": room["name"], **counts}}

    async def update_room_context(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        await self.s.db.execute(
            "UPDATE rooms SET shared_context=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
            (_str(msg, "shared_context"), room_id))
        await self.s.db.commit()
        return {}

    # ---------------- sekmeler ----------------
    async def discover_tabs(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        tabs = await self.s.browser.list_tabs()
        cache = {f"t{n}": t for n, t in enumerate(tabs)}
        self.s.tab_cache[room_id] = cache
        results = await discover_and_update(self.s.db, room_id, list(PROVIDERS), tabs)
        out: dict[str, Any] = {}
        for prov, res in results.items():
            cands = [{"tab_id": tid, "url": t.url, "title": t.title}
                     for tid, t in cache.items() if _provider_of(t.url) == prov]
            if res.tab is not None:
                self.s.pages[(room_id, prov)] = res.tab.page
            elif res.status != "bound":
                self.s.pages.pop((room_id, prov), None)
            out[prov] = {"status": res.status, "stage": res.stage,
                         "url": res.tab.url if res.tab else None,
                         "title": res.tab.title if res.tab else None, "candidates": cands}
        return {"providers": out}

    async def bind_tab(self, msg: dict) -> dict:
        """Kullanicinin acik secimiyle sekmeyi baglar (bind_tab ve confirm_rebind)."""
        room_id, prov = _int(msg, "room_id"), _provider(msg)
        tab = self.s.tab_cache.get(room_id, {}).get(_str(msg, "tab_id", max_len=40))
        if tab is None:
            raise CommandError("sekme bulunamadi; once 'Sekmeleri Tara' yapin")
        try:
            await confirm_rebind(self.s.db, room_id, prov, tab)
        except ValueError as exc:
            raise CommandError(str(exc))
        self.s.pages[(room_id, prov)] = tab.page
        return {"provider": prov, "url": tab.url, "title": tab.title, "status": "bound"}

    # ---------------- ajanlar ----------------
    async def update_agent_role(self, msg: dict) -> dict:
        """Ajanin aktifligi, rol sablonu ve ek talimati. Sablonlu rolde rol adi sablon etiketidir; 'custom'da serbest ad."""
        room_id, prov = _int(msg, "room_id"), _provider(msg)
        await self._room(room_id)
        is_active = msg.get("is_active", True)
        if not isinstance(is_active, bool):
            raise CommandError("'is_active' mantiksal olmali")
        role_key = _str(msg, "role_key", required=False, default="custom", max_len=40)
        if role_key not in ROLE_IDS:
            raise CommandError(f"gecersiz rol sablonu: {role_key}")
        custom_name = _str(msg, "role_name", required=False, max_len=100).strip()
        role_name = custom_name if role_key == "custom" else template(role_key)["label"]
        cur = await self.s.db.execute(
            "UPDATE room_agents SET role_key=?, role_name=?, system_prompt=?, is_active=? WHERE room_id=? AND provider=?",
            (role_key, role_name, _str(msg, "system_prompt", required=False, max_len=4000), int(is_active), room_id, prov))
        if cur.rowcount == 0:
            raise CommandError("ajan bulunamadi")
        await self.s.db.commit()
        rows = await self._rows("SELECT * FROM room_agents WHERE room_id=? AND provider=?", room_id, prov)
        return {"agent": rows[0]}

    # ---------------- calisma ----------------
    async def start_run(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        prompt = _str(msg, "prompt").strip()
        if not prompt:
            raise CommandError("mesaj bos olamaz")
        try:
            mode = RunMode(_str(msg, "mode", required=False, default="sequential"))
        except ValueError:
            raise CommandError("gecersiz mod")
        rounds = msg.get("rounds", 2)
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not (2 <= rounds <= MAX_ROUNDS):
            raise CommandError(f"tur sayisi 2-{MAX_ROUNDS} arasinda olmali")
        if await self._active_run(room_id):
            raise CommandError("bu odada zaten aktif bir calisma var")

        agents = await self._rows(
            "SELECT provider FROM room_agents WHERE room_id=? AND is_active=1 ORDER BY turn_order, id", room_id)
        if not agents:
            raise CommandError("aktif ajan yok")
        if mode == RunMode.targeted:
            names = {m.lower() for m in re.findall(r"@(\w+)", prompt)}
            needed = [a["provider"] for a in agents if a["provider"] in names]
            if not needed:
                raise CommandError("hedefli modda mesajda @gemini veya @claude olmali")
        else:
            needed = [a["provider"] for a in agents]

        missing = []
        for prov in needed:
            tabs = await self._rows("SELECT status FROM browser_tabs WHERE room_id=? AND provider=?", room_id, prov)
            if (room_id, prov) not in self.s.pages or not tabs or tabs[0]["status"] != "bound":
                missing.append(prov)
        if missing:
            raise CommandError("sekmesi bağlı olmayan ajan: " + ", ".join(missing) + " (önce sekmeleri tarayıp bağlayın)")
        for prov in needed:
            self.s.orch.drivers[prov] = self.s.driver_factory(prov, self.s.pages[(room_id, prov)])

        run_id = await self.s.orch.start_run(room_id, prompt, mode, rounds if mode == RunMode.autonomous else None)
        return {"run_id": run_id}

    async def pause_run(self, msg: dict) -> dict:
        self.s.orch.pause(self._check_run(_str(msg, "run_id", max_len=64)))
        return {}

    async def stop_run(self, msg: dict) -> dict:
        self.s.orch.stop(self._check_run(_str(msg, "run_id", max_len=64)))
        return {}

    async def resume_run(self, msg: dict) -> dict:
        run_id = self._check_run(_str(msg, "run_id", max_len=64))
        text = _str(msg, "text", required=False).strip()
        if text:
            self.s.orch.interject(run_id, text)
        accept = msg.get("accept_uncertain", False)
        if not isinstance(accept, bool):
            raise CommandError("'accept_uncertain' mantiksal olmali")
        self.s.orch.resume(run_id, accept_uncertain=accept)
        return {}

    async def interject(self, msg: dict) -> dict:
        run_id = self._check_run(_str(msg, "run_id", max_len=64))
        text = _str(msg, "text").strip()
        if not text:
            raise CommandError("mesaj bos olamaz")
        self.s.orch.interject(run_id, text)
        return {}

    # ---------------- kararlar / disa aktarim ----------------
    async def mark_decision(self, msg: dict) -> dict:
        try:
            category = DecisionCategory(_str(msg, "category")).value
        except ValueError:
            raise CommandError("gecersiz kategori")
        rows = await self._rows("SELECT id, run_id, room_id, raw_content FROM messages WHERE id=?",
                                _str(msg, "message_id", max_len=64))
        if not rows:
            raise CommandError("mesaj bulunamadi")
        m = rows[0]
        content = _str(msg, "content", required=False).strip() or m["raw_content"]
        if not content.strip():
            raise CommandError("bos mesaj karar olarak isaretlenemez")
        cur = await self.s.db.execute(
            "INSERT INTO decisions (room_id, run_id, message_id, decision_type, category, content) VALUES (?,?,?,'decision',?,?)",
            (m["room_id"], m["run_id"], m["id"], category, content))
        await self.s.db.commit()
        dec = (await self._rows("SELECT * FROM decisions WHERE id=?", cur.lastrowid))[0]
        await self._broadcast("decision_added", dec)
        return {"decision": dec}

    async def add_goal(self, msg: dict) -> dict:
        """Proje hedefi ekler (decisions tablosunda decision_type='goal'); ortak teknik baglamdan ayridir."""
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        content = _str(msg, "content", max_len=2000).strip()
        if not content:
            raise CommandError("hedef bos olamaz")
        cur = await self.s.db.execute(
            "INSERT INTO decisions (room_id, decision_type, category, content) VALUES (?, 'goal', NULL, ?)",
            (room_id, content))
        await self.s.db.commit()
        goal = (await self._rows("SELECT * FROM decisions WHERE id=?", cur.lastrowid))[0]
        await self._broadcast("decision_added", goal)
        return {"goal": goal}

    async def delete_goal(self, msg: dict) -> dict:
        goal_id = _int(msg, "goal_id")
        rows = await self._rows("SELECT id, room_id FROM decisions WHERE id=? AND decision_type='goal'", goal_id)
        if not rows:
            raise CommandError("hedef bulunamadi")
        await self.s.db.execute("DELETE FROM decisions WHERE id=?", (goal_id,))
        await self.s.db.commit()
        await self._broadcast("decision_removed", {"id": goal_id, "room_id": rows[0]["room_id"]})
        return {}

    # ---------------- karardan uygulamaya (VS Code + Claude Code) ----------------
    async def _save_workspace(self, room_id: int, path) -> None:
        await self.s.db.execute(
            "UPDATE rooms SET workspace_path=?, project_path=COALESCE(project_path, ?), "
            "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (str(path), str(path), room_id))
        await self.s.db.commit()

    async def pick_workspace(self, msg: dict) -> dict:
        """Sunucu tarafinda yerel klasor secici penceresini acar ve secilen klasoru odaya kaydeder."""
        room_id = _int(msg, "room_id")
        room = await self._room(room_id)
        try:
            chosen = await self.s.launcher.pick_folder(room.get("workspace_path"))
        except WorkspaceError as exc:
            return {"unavailable": True, "message": str(exc)}
        if not chosen:
            return {"cancelled": True}
        try:
            path = validate_workspace(chosen)
        except WorkspaceError as exc:
            raise CommandError(str(exc))
        await self._save_workspace(room_id, path)
        return {"workspace_path": str(path)}

    async def set_workspace(self, msg: dict) -> dict:
        """Elle yazilan klasor yolunu dogrular (yerel yol dogrulayici) ve odaya kaydeder."""
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        try:
            path = validate_workspace(_str(msg, "path", max_len=500))
        except WorkspaceError as exc:
            raise CommandError(str(exc))
        await self._save_workspace(room_id, path)
        return {"workspace_path": str(path)}

    async def launch_implementation(self, msg: dict) -> dict:
        """Uygulama promptunu .warroom_task.md olarak yazar, panoya kopyalar, VS Code'u acar (istege bagli claude terminali)."""
        room_id = _int(msg, "room_id")
        room = await self._room(room_id)
        open_terminal = msg.get("open_terminal", False)
        if not isinstance(open_terminal, bool):
            raise CommandError("'open_terminal' mantiksal olmali")
        mode = _str(msg, "mode", required=False, default="prepare", max_len=20)
        if mode not in ("prepare", "send"):
            raise CommandError("gecersiz mod: 'prepare' (yalniz hazirla) veya 'send' (VS Code Claude Code'a gonder)")
        ws = room.get("workspace_path")
        if not ws:
            return {"needs_workspace": True, "reason": "Proje klasörü henüz tanımlı değil"}
        try:
            workspace = validate_workspace(ws)
        except WorkspaceError as exc:
            return {"needs_workspace": True, "reason": str(exc)}
        rows = await self._rows(
            "SELECT id, implementation_prompt FROM messages WHERE room_id=? AND kind='final_decision' AND status='completed' "
            "AND COALESCE(implementation_prompt,'')<>'' ORDER BY created_at DESC, rowid DESC LIMIT 1", room_id)
        if not rows:
            raise CommandError("Henüz uygulama promptu yok; önce Otonom modda bir ortak karar üretin")
        try:
            return await asyncio.to_thread(run_launch, workspace, rows[0]["implementation_prompt"], self.s.launcher, open_terminal, mode)
        except WorkspaceError as exc:
            raise CommandError(str(exc))

    async def open_claude_terminal(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        room = await self._room(room_id)
        try:
            workspace = validate_workspace(room.get("workspace_path") or "")
        except WorkspaceError as exc:
            return {"needs_workspace": True, "reason": str(exc)}
        ok, info = await asyncio.to_thread(self.s.launcher.open_terminal, workspace)
        return {"terminal_ok": ok, "info": info}

    async def export_markdown(self, msg: dict) -> dict:
        room_id = _int(msg, "room_id")
        await self._room(room_id)
        filename, md = await build_markdown(self.s.db, room_id)
        return {"filename": filename, "markdown": md}


def _provider_of(url: str) -> str | None:
    from app.browser.tab_discovery import PROVIDER_DOMAINS
    dom = domain_of(url)
    return next((p for p, doms in PROVIDER_DOMAINS.items() if dom in doms), None)
