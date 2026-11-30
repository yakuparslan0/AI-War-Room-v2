"""Uctan uca: HTTP + WebSocket komut akisi (oda, sekme, tur, durdurma, karar, disa aktarim)."""
import itertools
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.browser.browser_manager import BrowserManager
from app.browser.tab_discovery import TabInfo
from app.drivers.mock_driver import MockWebDriver
from app.main import create_app
from app.models import DriverResult, MessageStatus
from tests.conftest import FakeLauncher

TOKEN = "int-token-xyz"
HDR = {"origin": "http://127.0.0.1:8080", "host": "127.0.0.1:8080"}
_ids = itertools.count(1)

TABS = [
    TabInfo("https://gemini.google.com/app/1", "Gemini Sohbet", page="PAGE-G"),
    TabInfo("https://claude.ai/chat/aaa", "Claude A", page="PAGE-C1"),
    TabInfo("https://claude.ai/chat/bbb", "Claude B", page="PAGE-C2"),
    TabInfo("https://chatgpt.com/c/abc", "ChatGPT Sohbet", page="PAGE-CG"),
    TabInfo("https://example.com", "x", page="PAGE-X"),
]


class FakeHandle:
    def __init__(self, tabs):
        self._tabs = tabs

    def is_connected(self):
        return True

    async def tabs(self):
        return self._tabs

    async def close(self):
        pass


class Rig:
    def __init__(self, client, ws):
        self.client, self.ws, self.events = client, ws, []
        self.drivers = {"gemini": MockWebDriver("gemini", ["G-cevap"]), "claude": MockWebDriver("claude", ["C-cevap"]),
                        "chatgpt": MockWebDriver("chatgpt", ["X-cevap"])}
        self.launcher = FakeLauncher()

    def rpc(self, cmd, **p):
        rid = next(_ids)
        self.ws.send_json({"id": rid, "cmd": cmd, **p})
        while True:
            m = self.ws.receive_json()
            if m.get("id") == rid:
                return m
            if "event" in m:
                self.events.append(m)

    def ok(self, cmd, **p):
        r = self.rpc(cmd, **p)
        assert r["ok"], r
        return r["data"]

    def err(self, cmd, **p):
        r = self.rpc(cmd, **p)
        assert not r["ok"], r
        return r["error"]

    def wait(self, room_id, pred, timeout=10.0):
        end = time.time() + timeout
        while time.time() < end:
            d = self.ok("get_room", room_id=room_id)
            if pred(d):
                return d
            time.sleep(0.05)
        raise AssertionError("zaman asimi")

    def idle(self, room_id):
        d = self.wait(room_id, lambda d: d["active_run"] is None)
        self.ok("list_rooms")  # olay kuyrugunu bosalt
        self.ok("list_rooms")
        return d

    def statuses(self):
        return [e["data"]["status"] for e in self.events if e["event"] == "run_status"]

    def bind_all(self, room_id):
        scan = self.ok("discover_tabs", room_id=room_id)["providers"]
        if scan["claude"]["status"] == "needs_rebind":
            cid = next(c["tab_id"] for c in scan["claude"]["candidates"] if c["url"].endswith("/aaa"))
            self.ok("confirm_rebind", room_id=room_id, provider="claude", tab_id=cid)
        return scan


@pytest.fixture
def rig(tmp_path):
    async def conn(url):
        return FakeHandle(TABS)

    import shutil
    from pathlib import Path
    cfg = tmp_path / "config"  # cooldown=0'li hizli yapilandirma (gercek selectors.json kopyalanir)
    cfg.mkdir()
    shutil.copy(Path(__file__).parent.parent / "config" / "selectors.json", cfg / "selectors.json")
    (cfg / "providers.json").write_text(json.dumps(
        {"defaults": {"cooldown_seconds": 0, "timeout_seconds": 5, "max_transfer_chars": 4000}, "providers": {}}), encoding="utf-8")
    holder = {}
    launcher = FakeLauncher()
    app = create_app(tmp_path / "i.db", session_token=TOKEN, browser_manager=BrowserManager(connector=conn),
                     driver_factory=lambda prov, page: holder["rig"].drivers[prov], config_dir=cfg, launcher=launcher)
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        with c.websocket_connect("/ws", headers=HDR) as ws:
            ws.send_text(json.dumps({"type": "auth", "token": TOKEN}))
            assert ws.receive_json()["event"] == "ready"
            r = Rig(c, ws)
            r.launcher = launcher
            holder["rig"] = r
            yield r


def new_room(rig, **kw):
    return rig.ok("create_room", name=kw.pop("name", "Oda 1"), **kw)["room_id"]


# ---------------- HTTP ----------------
def test_index_injects_token_and_security_headers(rig):
    r = rig.client.get("/")
    assert r.status_code == 200
    assert TOKEN in r.text and "__SESSION_TOKEN__" not in r.text
    assert 'name="session-token"' in r.text and "?token=" not in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"


def test_index_rejects_foreign_host_and_static_served(rig):
    assert rig.client.get("/", headers={"host": "evil.com"}).status_code == 400
    assert rig.client.get("/static/app.js").status_code == 200
    assert rig.client.get("/static/styles.css").headers["content-type"].startswith("text/css")
    assert rig.client.get("/static/app.js", headers={"host": "evil.com"}).status_code == 400


def test_static_files_have_no_external_resources_or_inline_handlers():
    from pathlib import Path
    root = Path(__file__).parent.parent / "static"
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "styles.css").read_text(encoding="utf-8")
    import re
    for text in (html, js, css):
        assert "http://" not in text and "https://" not in text and "cdn" not in text.lower()
    assert " style=" not in html and " onclick=" not in html and "<script>" not in html
    # model ciktisi guvenli basilir: HTML enjeksiyonu saglayan API'ler kullanilmaz (yorumlar haric)
    code = re.sub(r"/\*.*?\*/", "", js, flags=re.DOTALL)
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML|document\.write|\beval\(|new Function", code)


# ---------------- odalar ----------------
def test_room_lifecycle_and_agent_config(rig):
    rid = new_room(rig, shared_context="ilk bağlam", project_path="C:/p")
    assert [r["id"] for r in rig.ok("list_rooms")["rooms"]] == [rid]
    d = rig.ok("get_room", room_id=rid)
    assert [a["provider"] for a in d["agents"]] == ["gemini", "claude", "chatgpt"]
    assert all(a["provider_state"] == "ready" for a in d["agents"])
    rig.ok("update_room_context", room_id=rid, shared_context="yeni bağlam")
    rig.ok("update_agent_role", room_id=rid, provider="claude", role_name="Eleştirmen", system_prompt="Hataları bul", is_active=False)
    d = rig.ok("get_room", room_id=rid)
    claude = next(a for a in d["agents"] if a["provider"] == "claude")
    assert d["room"]["shared_context"] == "yeni bağlam"
    assert (claude["role_name"], claude["system_prompt"], claude["is_active"]) == ("Eleştirmen", "Hataları bul", 0)


def test_validation_errors(rig):
    assert "bilinmeyen" in rig.err("nope")
    assert "gerekli" in rig.err("create_room")
    assert "bos" in rig.err("create_room", name="   ")
    assert "tam sayi" in rig.err("get_room", room_id="1")
    assert "tam sayi" in rig.err("get_room", room_id=True)
    assert "bulunamadi" in rig.err("get_room", room_id=999)
    rid = new_room(rig)
    assert "gecersiz saglayici" in rig.err("update_agent_role", room_id=rid, provider="bard")
    assert "mantiksal" in rig.err("update_agent_role", room_id=rid, provider="claude", is_active="evet")
    assert "gecersiz kategori" in rig.err("mark_decision", message_id="x", category="zzz")
    assert "calisma bulunamadi" in rig.err("pause_run", run_id="yok")
    rig.ws.send_text("not json")
    assert rig.ws.receive_json()["ok"] is False
    rig.ws.send_text(json.dumps([1, 2]))
    assert rig.ws.receive_json()["ok"] is False


# ---------------- sekmeler ----------------
def test_tab_discovery_and_rebind_flow(rig):
    rid = new_room(rig)
    assert "sekmesi bağlı olmayan" in rig.err("start_run", room_id=rid, prompt="x")
    scan = rig.ok("discover_tabs", room_id=rid)["providers"]
    assert scan["gemini"]["status"] == "bound" and scan["gemini"]["url"].endswith("/app/1")
    assert scan["claude"]["status"] == "needs_rebind" and len(scan["claude"]["candidates"]) == 2
    assert scan["chatgpt"]["status"] == "bound" and scan["chatgpt"]["url"].endswith("/c/abc")
    assert "example.com" not in json.dumps(scan)
    assert "sekme bulunamadi" in rig.err("confirm_rebind", room_id=rid, provider="claude", tab_id="t99")
    # Gemini adayi Claude'a baglanamaz
    gem_tab = scan["gemini"]["candidates"][0]["tab_id"]
    assert "sekmesi degil" in rig.err("bind_tab", room_id=rid, provider="claude", tab_id=gem_tab)
    cid = next(c["tab_id"] for c in scan["claude"]["candidates"] if c["url"].endswith("/aaa"))
    assert rig.ok("confirm_rebind", room_id=rid, provider="claude", tab_id=cid)["status"] == "bound"
    again = rig.ok("discover_tabs", room_id=rid)["providers"]
    assert again["claude"]["status"] == "bound" and again["claude"]["url"].endswith("/aaa")
    tabs = {t["provider"]: t["status"] for t in rig.ok("get_room", room_id=rid)["tabs"]}
    assert tabs == {"gemini": "bound", "claude": "bound", "chatgpt": "bound"}


# ---------------- calismalar ----------------
def test_sequential_run_end_to_end_with_events(rig):
    rid = new_room(rig, shared_context="BAĞLAM-X")
    rig.ok("update_agent_role", room_id=rid, provider="gemini", role_name="Mimar", system_prompt="TALIMAT-G", is_active=True)
    rig.bind_all(rid)
    run_id = rig.ok("start_run", room_id=rid, prompt="Görev Z", mode="sequential")["run_id"]
    d = rig.idle(rid)
    msgs = d["messages"]
    senders = [(m["sender_type"], m["status"]) for m in msgs]
    assert senders == [("user", "completed"), ("gemini", "completed"), ("claude", "completed")]
    assert "TALIMAT-G" in rig.drivers["gemini"].prompts[0] and "BAĞLAM-X" in rig.drivers["gemini"].prompts[0]
    assert "G-cevap" in rig.drivers["claude"].prompts[0]
    assert rig.statuses()[-1] == "completed"
    live = [e["data"] for e in rig.events if e["event"] == "message" and e["data"]["sender_type"] == "claude"]
    assert live and live[0]["room_id"] == rid and live[0]["run_id"] == run_id
    upd = [e["data"] for e in rig.events if e["event"] == "message_update" and e["data"].get("raw_content") == "C-cevap"]
    assert upd and upd[0]["status"] == "completed"


def test_start_run_guards(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    assert "bos" in rig.err("start_run", room_id=rid, prompt="  ")
    assert "gecersiz mod" in rig.err("start_run", room_id=rid, prompt="x", mode="paralel")
    assert "tur sayisi" in rig.err("start_run", room_id=rid, prompt="x", mode="autonomous", rounds=9)
    assert "tur sayisi" in rig.err("start_run", room_id=rid, prompt="x", mode="autonomous", rounds=1)
    assert "@gemini" in rig.err("start_run", room_id=rid, prompt="mention yok", mode="targeted")
    rig.ok("update_agent_role", room_id=rid, provider="gemini", is_active=False)
    rig.ok("update_agent_role", room_id=rid, provider="claude", is_active=False)
    assert "aktif ajan yok" in rig.err("start_run", room_id=rid, prompt="x")


def test_targeted_run_only_hits_mentioned_agent(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.ok("start_run", room_id=rid, prompt="@claude sen bak", mode="targeted")
    rig.idle(rid)
    assert len(rig.drivers["claude"].prompts) == 1 and rig.drivers["gemini"].prompts == []


def test_autonomous_runs_requested_rounds(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].script = [lambda p: "g" * (len(p) + 7) + " farklı A"]
    rig.drivers["claude"].script = [lambda p: "c" * (len(p) + 9) + " başka B"]
    rig.ok("start_run", room_id=rid, prompt="tartış", mode="autonomous", rounds=3)
    rig.idle(rid)
    assert len(rig.drivers["gemini"].prompts) == 3


def test_pause_resume_stop_and_double_start(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].delay = 0.3
    run_id = rig.ok("start_run", room_id=rid, prompt="x")["run_id"]
    assert "zaten aktif" in rig.err("start_run", room_id=rid, prompt="y")
    rig.ok("pause_run", run_id=run_id)
    d = rig.wait(rid, lambda d: d["active_run"] and d["active_run"]["status"] == "paused")
    assert rig.drivers["claude"].prompts == []  # duraklatildigi icin claude baslamadi
    rig.ok("resume_run", run_id=run_id)
    rig.idle(rid)
    assert len(rig.drivers["claude"].prompts) == 1 and rig.statuses()[-1] == "completed"

    # durdur
    rig.events.clear()
    run2 = rig.ok("start_run", room_id=rid, prompt="z")["run_id"]
    rig.ok("pause_run", run_id=run2)
    rig.wait(rid, lambda d: d["active_run"] and d["active_run"]["status"] == "paused")
    before = len(rig.drivers["claude"].prompts)
    rig.ok("stop_run", run_id=run2)
    rig.idle(rid)
    assert rig.statuses()[-1] == "aborted" and len(rig.drivers["claude"].prompts) == before
    assert "bitti" in rig.err("pause_run", run_id=run2)


def test_uncertain_reply_waits_then_accept_and_interject(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].script = [DriverResult(status=MessageStatus.completion_uncertain, text="YARIM-METIN", error_detail="zaman asimi")]
    run_id = rig.ok("start_run", room_id=rid, prompt="x")["run_id"]
    d = rig.wait(rid, lambda d: d["active_run"] and d["active_run"]["status"] == "waiting_for_user")
    g = next(m for m in d["messages"] if m["sender_type"] == "gemini")
    assert g["status"] == "completion_uncertain" and g["error_detail"] == "zaman asimi"
    assert rig.drivers["claude"].prompts == []
    assert "mantiksal" in rig.err("resume_run", run_id=run_id, accept_uncertain="evet")
    rig.ok("resume_run", run_id=run_id, accept_uncertain=True, text="Araya girdim: UDP yok")
    d = rig.idle(rid)
    p = rig.drivers["claude"].prompts[0]
    assert "YARIM-METIN" in p and "UDP yok" in p
    assert any(m["sender_type"] == "user" and "UDP yok" in m["raw_content"] for m in d["messages"])


def test_rate_limited_agent_state_pushed_to_client(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].script = [DriverResult(status=MessageStatus.failed, rate_limited=True, error_detail="kota")]
    rig.ok("start_run", room_id=rid, prompt="x")
    d = rig.idle(rid)
    assert next(a for a in d["agents"] if a["provider"] == "gemini")["provider_state"] == "rate_limited"
    assert any(e["event"] == "agent_state" and e["data"]["state"] == "rate_limited" for e in rig.events)


# ---------------- kararlar + disa aktarim ----------------
def test_mark_decisions_and_export_markdown(rig):
    rid = new_room(rig, name="Kayak/Sim: v2")
    rig.bind_all(rid)
    code_reply = "Öneri:\n\n```python\nprint('merhaba')\n```\n- RISK: yarış durumu"
    rig.drivers["gemini"].script = [code_reply]
    rig.ok("start_run", room_id=rid, prompt="Plan?")
    d = rig.idle(rid)
    gem = next(m for m in d["messages"] if m["sender_type"] == "gemini")
    cl = next(m for m in d["messages"] if m["sender_type"] == "claude")

    for cat in ("consensus", "disagreement", "risk", "solution", "open_question"):
        dec = rig.ok("mark_decision", message_id=cl["id"], category=cat)["decision"]
        assert dec["category"] == cat and dec["content"] == "C-cevap" and dec["room_id"] == rid
    risk = rig.ok("mark_decision", message_id=gem["id"], category="risk", content="Yarış durumu çözülmeli")["decision"]
    assert risk["message_id"] == gem["id"]
    rig.ok("list_rooms")
    assert sum(1 for e in rig.events if e["event"] == "decision_added") == 6
    assert len(rig.ok("get_room", room_id=rid)["decisions"]) == 6

    out = rig.ok("export_markdown", room_id=rid)
    md = out["markdown"]
    assert out["filename"] == "warroom_Kayak_Sim_v2.md" and "/" not in out["filename"]
    assert md.startswith("# Kayak/Sim: v2")
    assert "```python\nprint('merhaba')\n```" in md          # kod blogu korunur
    assert "Plan?" in md and "C-cevap" in md
    for title in ("Uzlaşı", "Anlaşmazlık", "Risk", "Çözüm", "Açık Soru"):
        assert f"### {title}" in md
    assert "Yarış durumu çözülmeli" in md and "## Kararlar ve riskler" in md


def test_export_empty_room_and_mark_empty_message(rig):
    rid = new_room(rig)
    md = rig.ok("export_markdown", room_id=rid)["markdown"]
    assert "Henüz tartışma yok" in md and "İşaretlenmiş karar yok" in md
    assert "bulunamadi" in rig.err("mark_decision", message_id="yok", category="risk")


def test_ws_commands_require_auth_first(rig):
    with rig.client.websocket_connect("/ws", headers=HDR) as ws2:
        ws2.send_text(json.dumps({"id": 1, "cmd": "list_rooms"}))  # token yerine komut
        with pytest.raises(Exception):
            ws2.receive_json()


# ---------------- Faz 3.1: ortak karar / canli akis / arayuz yapisi ----------------
def test_autonomous_run_produces_final_decision_live_chunks_and_export(rig):
    rid = new_room(rig, name="Ortak Karar Odası")
    rig.bind_all(rid)
    rig.drivers["claude"].chunks = ["Kısm", "Kısmi çıktı"]
    rig.drivers["claude"].script = ["C-cevap"]
    rig.ok("start_run", room_id=rid, prompt="Soru nedir?", mode="autonomous", rounds=2)
    d = rig.idle(rid)

    finals = [m for m in d["messages"] if m["kind"] == "final_decision"]
    assert len(finals) == 1 and finals[0]["sender_type"] == "claude" and finals[0]["status"] == "completed"
    assert [m["kind"] for m in d["messages"] if m["sender_type"] == "gemini"] == ["normal", "normal"]
    assert "Nihai Karar & Gerekçe" in rig.drivers["claude"].prompts[-1]

    prog = [e["data"] for e in rig.events if e["event"] == "progress"]
    assert prog[0]["total"] == 5 and prog[-1]["phase"] == "synthesis"
    live_new = [e["data"] for e in rig.events if e["event"] == "message" and e["data"]["kind"] == "final_decision"]
    assert len(live_new) == 1  # arayuz bu olayla ortak karar kartini acar
    chunks = [e["data"]["raw_content"] for e in rig.events
              if e["event"] == "message_update" and e["data"].get("status") == "generating" and "raw_content" in e["data"]]
    assert "Kısm" in chunks and "Kısmi çıktı" in chunks  # akis sirasinda canli metin yayinlandi
    assert rig.statuses()[-1] == "completed"

    dec = rig.ok("mark_decision", message_id=finals[0]["id"], category="solution")["decision"]
    assert dec["category"] == "solution"
    md = rig.ok("export_markdown", room_id=rid)["markdown"]
    assert "## Ortak Karar (Nihai Çözüm)" in md and "C-cevap" in md and "Ortak Karar (Sentez)" in md
    assert md.index("## Ortak Karar") < md.index("## Ortak proje bağlamı")


def test_old_database_is_migrated_with_kind_column(tmp_path):
    import sqlite3
    db_file = tmp_path / "old.db"
    con = sqlite3.connect(db_file)
    con.executescript("""
      CREATE TABLE rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, project_path TEXT,
        shared_context TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT);
      CREATE TABLE runs (id TEXT PRIMARY KEY, room_id INTEGER, mode TEXT, max_rounds INTEGER DEFAULT 2,
        current_round INTEGER DEFAULT 0, status TEXT, started_at TEXT, ended_at TEXT);
      CREATE TABLE messages (id TEXT PRIMARY KEY, run_id TEXT, room_id INTEGER, round_number INTEGER DEFAULT 0,
        sender_type TEXT, target_agent TEXT, raw_content TEXT DEFAULT '', summary_content TEXT, injected_prompt TEXT,
        status TEXT, error_detail TEXT, latency_ms INTEGER, created_at TEXT);
      INSERT INTO rooms (name) VALUES ('eski');
      INSERT INTO runs (id, room_id, mode, status) VALUES ('r1', 1, 'sequential', 'completed');
      INSERT INTO messages (id, run_id, room_id, sender_type, status) VALUES ('m1','r1',1,'claude','completed');
    """)
    con.commit()
    con.close()
    import asyncio
    from app import database

    async def go():
        db = await database.connect(db_file)
        await database.connect(db_file)  # ikinci kez: idempotent
        cur = await db.execute("SELECT kind FROM messages WHERE id='m1'")
        row = await cur.fetchone()
        await db.close()
        return row["kind"]

    assert asyncio.run(go()) == "normal"


def test_ui_structure_has_four_views_status_pills_and_memory_panel():
    from pathlib import Path
    root = Path(__file__).parent.parent / "static"
    html = (root / "index.html").read_text(encoding="utf-8")
    js = (root / "app.js").read_text(encoding="utf-8")
    css = (root / "styles.css").read_text(encoding="utf-8")
    for view in ("decision", "flow", "compare", "logs"):
        assert f'data-view="{view}"' in html
    for label in ("Ortak Karar", "Tartışma Akışı", "Yan Yana Karşılaştırma", "İşlem ve Hata Geçmişi",
                  "Proje Hafızası", "Kabul Edilen Çözümler", "Teknik Notlar", "Hedefler", "Markdown Dışa Aktar"):
        assert label in html
    for text in ("Yanıtlıyor...", "Ortak Karar Hazırlanıyor...", "Bağlı"):
        assert text in js
    assert "final_decision" in js and "progress" in js
    assert "font: 17px/1.65" in css  # buyuk okunabilir taban olcek


# ---------------- Faz 3.2: hedefler (decision_type='goal') ve capraz istem ----------------
def test_goals_add_delete_events_export_and_prompt(rig):
    rid = new_room(rig, shared_context="KISIT: 5V")
    rig.bind_all(rid)
    g1 = rig.ok("add_goal", room_id=rid, content="Gecikme 20 ms altında")["goal"]
    g2 = rig.ok("add_goal", room_id=rid, content="Pil ömrü 8 saat")["goal"]
    assert g1["decision_type"] == "goal" and g1["category"] is None
    assert "bos" in rig.err("add_goal", room_id=rid, content="   ")
    assert "gerekli" in rig.err("add_goal", room_id=rid)
    assert "bulunamadi" in rig.err("add_goal", room_id=999, content="x")
    d = rig.ok("get_room", room_id=rid)
    assert [x["content"] for x in d["decisions"] if x["decision_type"] == "goal"] == ["Gecikme 20 ms altında", "Pil ömrü 8 saat"]
    assert d["room"]["shared_context"] == "KISIT: 5V"  # baglam goal'lardan bagimsiz kalir

    rig.ok("start_run", room_id=rid, prompt="Mimari?", mode="sequential")
    rig.idle(rid)
    p = rig.drivers["gemini"].prompts[0]
    assert "[Proje Hedefleri]\n- Gecikme 20 ms altında\n- Pil ömrü 8 saat" in p and "[Ortak Proje Bağlamı]\nKISIT: 5V" in p

    md = rig.ok("export_markdown", room_id=rid)["markdown"]
    assert "## Hedefler\n\n- Gecikme 20 ms altında\n- Pil ömrü 8 saat" in md
    assert "İşaretlenmiş karar yok" in md  # hedefler karar/risk bolumune karismaz

    rig.ok("delete_goal", goal_id=g2["id"])
    assert "hedef bulunamadi" in rig.err("delete_goal", goal_id=g2["id"])
    assert sum(1 for e in rig.events if e["event"] == "decision_added" and e["data"]["decision_type"] == "goal") == 2
    assert [e["data"]["id"] for e in rig.events if e["event"] == "decision_removed"] == [g2["id"]]
    # mark_decision ile eklenen bir karar goal olarak silinemez
    msg = next(m for m in rig.ok("get_room", room_id=rid)["messages"] if m["sender_type"] == "gemini")
    dec = rig.ok("mark_decision", message_id=msg["id"], category="risk")["decision"]
    assert dec["decision_type"] == "decision"
    assert "hedef bulunamadi" in rig.err("delete_goal", goal_id=dec["id"])


def test_two_agents_receive_each_others_replies_through_the_whole_stack(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].script = ["GEM-BIRINCI-ONERI", "GEM-GUNCEL"]
    rig.drivers["claude"].script = ["CLA-ELESTIRI", "CLA-TUR2", "CLA-SENTEZ"]
    rig.ok("start_run", room_id=rid, prompt="Soru", mode="autonomous", rounds=2)
    rig.idle(rid)
    g1, g2 = rig.drivers["gemini"].prompts
    c1, c_r2, c2 = rig.drivers["claude"].prompts   # Tur 1, Tur 2, sentez
    assert "GEM-BIRINCI-ONERI" in c1 and "[Gemini'nin 1. Tur Yanıtı:" in c1
    assert "CLA-ELESTIRI" in g2 and "[Claude'un Eleştirisi:" in g2 and "GEM-BIRINCI-ONERI" in g2
    assert all(x in c2 for x in ("GEM-BIRINCI-ONERI", "CLA-ELESTIRI", "GEM-GUNCEL")) and "Uygulama Adımları" in c2
    assert "CLA-ELESTIRI" not in g1 and "GEM-BIRINCI-ONERI" not in g1
