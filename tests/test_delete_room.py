"""Proje odasi silme: delete_room komutu (veritabani, bellek, olay, WebSocket) ve arayuz yapisi."""
import asyncio
import re
from pathlib import Path

from app.commands import CommandHandler, Services
from app.drivers.mock_driver import MockWebDriver
from app.engine.orchestrator import Orchestrator
from app.models import RunMode
from tests.conftest import FAST_CFG, FakeLauncher
from tests.test_integration import new_room, rig  # noqa: F401  (rig fixture)

ROOT = Path(__file__).parent.parent
TABLES = ("room_agents", "browser_tabs", "runs", "messages", "decisions")


async def seed(db, name):
    """Bir odaya her tabloda kayit ekler; (room_id, ilk_mesaj_id) doner."""
    cur = await db.execute("INSERT INTO rooms (name, shared_context) VALUES (?, 'ctx')", (name,))
    rid = cur.lastrowid
    for i, p in enumerate(("gemini", "claude", "chatgpt")):
        await db.execute("INSERT INTO room_agents (room_id, provider, role_name, turn_order) VALUES (?,?,?,?)", (rid, p, p, i))
        await db.execute("INSERT INTO browser_tabs (room_id, provider, tab_url, status) VALUES (?,?,?, 'bound')", (rid, p, f"https://x/{p}"))
    run = f"run-{name}"
    await db.execute("INSERT INTO runs (id, room_id, mode, status) VALUES (?,?, 'sequential', 'completed')", (run, rid))
    for k in range(3):
        await db.execute("INSERT INTO messages (id, run_id, room_id, sender_type, status, raw_content) "
                         "VALUES (?,?,?, 'gemini', 'completed', 'x')", (f"m-{name}-{k}", run, rid))
    await db.execute("INSERT INTO decisions (room_id, run_id, message_id, decision_type, category, content) "
                     "VALUES (?,?,?, 'decision', 'risk', 'r')", (rid, run, f"m-{name}-0"))
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (?, 'goal', NULL, 'g')", (rid,))
    await db.commit()
    return rid, f"m-{name}-0"


async def count(db, table, rid):
    cur = await db.execute(f"SELECT COUNT(*) n FROM {table} WHERE room_id=?", (rid,))
    return (await cur.fetchone())["n"]


def make_handler(db, orch=None, events=None):
    async def bc(event, data):
        if events is not None:
            events.append((event, data))
    svc = Services(db=db, orch=orch or Orchestrator(db, {}, config=FAST_CFG), browser=None,
                   driver_factory=lambda *a: None, launcher=FakeLauncher())
    return CommandHandler(svc, bc), svc


async def test_delete_room_removes_every_related_row_and_keeps_other_rooms(db):
    a, _ = await seed(db, "A")
    b, mb = await seed(db, "B")
    events = []
    h, _svc = make_handler(db, events=events)
    r = await h.handle({"id": 7, "cmd": "delete_room", "room_id": a})
    assert r["ok"] and r["id"] == 7
    assert r["data"]["deleted"] == {"room_id": a, "name": "A", "decisions": 2, "messages": 3, "runs": 1,
                                    "room_agents": 3, "browser_tabs": 3}
    cur = await db.execute("SELECT COUNT(*) n FROM rooms WHERE id=?", (a,))
    assert (await cur.fetchone())["n"] == 0
    for t in TABLES:
        assert await count(db, t, a) == 0, t
    expected_b = {"room_agents": 3, "browser_tabs": 3, "runs": 1, "messages": 3, "decisions": 2}
    for t in TABLES:                                                           # B'ye dokunulmadi
        assert await count(db, t, b) == expected_b[t], t
    cur = await db.execute("SELECT message_id FROM decisions WHERE room_id=? AND decision_type='decision'", (b,))
    assert (await cur.fetchone())["message_id"] == mb                          # B'nin karari mesajina bagli kaldi
    assert events == [("room_deleted", {"room_id": a})]


async def test_delete_room_does_not_depend_on_foreign_key_pragma(db):
    a, _ = await seed(db, "A")
    await db.execute("PRAGMA foreign_keys=OFF")                                # CASCADE calismasa bile temizlenmeli
    h, _ = make_handler(db)
    assert (await h.handle({"cmd": "delete_room", "room_id": a}))["ok"]
    for t in TABLES:
        assert await count(db, t, a) == 0, t


async def test_delete_room_is_atomic_on_failure(db):
    a, _ = await seed(db, "A")

    class Failing:
        """db vekili: 'DELETE FROM runs' ortasinda hata verir (islem yarida kesilir)."""
        def __init__(self, inner):
            self._i = inner

        def __getattr__(self, n):
            return getattr(self._i, n)

        async def execute(self, sql, *a, **k):
            if "DELETE FROM runs" in sql:
                raise RuntimeError("disk dolu")
            return await self._i.execute(sql, *a, **k)

    async def noop(*_a):
        return None

    svc = Services(db=Failing(db), orch=Orchestrator(db, {}, config=FAST_CFG), browser=None,
                   driver_factory=lambda *a: None, launcher=FakeLauncher())
    r = await CommandHandler(svc, noop).handle({"cmd": "delete_room", "room_id": a})
    assert not r["ok"] and "Sunucu hatası" in r["error"] and "disk dolu" not in r["error"]   # ayrinti sizdirilmaz
    cur = await db.execute("SELECT COUNT(*) n FROM rooms WHERE id=?", (a,))
    assert (await cur.fetchone())["n"] == 1                                    # geri alindi: oda duruyor
    assert [await count(db, t, a) for t in TABLES] == [3, 3, 1, 3, 2]          # hicbir alt kayit kaybolmadi


async def test_delete_room_validation_and_unknown_room(db):
    h, _ = make_handler(db)
    assert "tam sayi" in (await h.handle({"cmd": "delete_room"}))["error"]
    assert "tam sayi" in (await h.handle({"cmd": "delete_room", "room_id": "1"}))["error"]
    assert "tam sayi" in (await h.handle({"cmd": "delete_room", "room_id": True}))["error"]
    assert "bulunamadi" in (await h.handle({"cmd": "delete_room", "room_id": 999}))["error"]
    a, _ = await seed(db, "A")
    assert (await h.handle({"cmd": "delete_room", "room_id": a}))["ok"]
    assert "bulunamadi" in (await h.handle({"cmd": "delete_room", "room_id": a}))["error"]   # ikinci silme


async def test_delete_room_refuses_while_run_is_active_then_works(db):
    cur = await db.execute("INSERT INTO rooms (name) VALUES ('R')")
    rid = cur.lastrowid
    await db.execute("INSERT INTO room_agents (room_id, provider, role_name, turn_order) VALUES (?, 'gemini', 'g', 0)", (rid,))
    await db.commit()
    orch = Orchestrator(db, {"gemini": MockWebDriver("gemini", ["G"], delay=0.3)}, config=FAST_CFG)
    h, _ = make_handler(db, orch)
    run_id = await orch.start_run(rid, "x", RunMode.sequential)
    await asyncio.sleep(0.05)
    r = await h.handle({"cmd": "delete_room", "room_id": rid})
    assert not r["ok"] and "devam eden bir çalışma" in r["error"]
    assert await count(db, "room_agents", rid) == 1 and await count(db, "runs", rid) == 1   # hicbir sey silinmedi
    await orch.wait(run_id)
    assert (await h.handle({"cmd": "delete_room", "room_id": rid}))["ok"]
    assert await count(db, "messages", rid) == 0 and await count(db, "runs", rid) == 0
    assert not orch.has_run(run_id)                                            # bellek kaydi da birakildi


async def test_delete_room_clears_in_memory_tab_state_only_for_that_room(db):
    a, _ = await seed(db, "A")
    b, _ = await seed(db, "B")
    h, svc = make_handler(db)
    svc.tab_cache.update({a: {"t0": object()}, b: {"t0": object()}})
    svc.pages.update({(a, "gemini"): "pageA", (a, "claude"): "pageA2", (b, "gemini"): "pageB"})
    assert (await h.handle({"cmd": "delete_room", "room_id": a}))["ok"]
    assert a not in svc.tab_cache and b in svc.tab_cache
    assert list(svc.pages) == [(b, "gemini")]


# ---------------------------------------------------------------- WebSocket uctan uca
def test_delete_room_end_to_end_over_websocket(rig, tmp_path):
    ws_dir = tmp_path / "proje"
    ws_dir.mkdir()
    keep_file = ws_dir / "onemli.txt"
    keep_file.write_text("diskteki dosya")
    a = new_room(rig, name="Silinecek", workspace_path=str(ws_dir))
    b = new_room(rig, name="Kalacak")
    rig.bind_all(a)
    rig.ok("add_goal", room_id=a, content="hedef A")
    rig.ok("start_run", room_id=a, prompt="x", mode="sequential")
    d = rig.idle(a)
    msg = next(m for m in d["messages"] if m["sender_type"] == "gemini")
    rig.ok("mark_decision", message_id=msg["id"], category="risk")
    rig.ok("add_goal", room_id=b, content="hedef B")

    r = rig.ok("delete_room", room_id=a)["deleted"]
    assert r["name"] == "Silinecek" and r["messages"] >= 3 and r["decisions"] == 2 and r["runs"] == 1
    assert [x["id"] for x in rig.ok("list_rooms")["rooms"]] == [b]
    assert "bulunamadi" in rig.err("get_room", room_id=a)
    assert "bulunamadi" in rig.err("export_markdown", room_id=a)
    assert "bulunamadi" in rig.err("delete_room", room_id=a)
    assert any(e["event"] == "room_deleted" and e["data"]["room_id"] == a for e in rig.events)
    assert len(rig.ok("get_room", room_id=b)["decisions"]) == 1                # B'nin hedefi duruyor
    assert keep_file.read_text() == "diskteki dosya" and ws_dir.exists()       # diskteki proje klasorune dokunulmadi
    assert new_room(rig, name="Yeni") > b                                      # silinen id yeniden kullanilmaz


def test_delete_room_while_running_over_websocket_then_after_stop(rig):
    rid = new_room(rig)
    rig.bind_all(rid)
    rig.drivers["gemini"].delay = 0.4
    run_id = rig.ok("start_run", room_id=rid, prompt="x", mode="sequential")["run_id"]
    assert "devam eden" in rig.err("delete_room", room_id=rid)
    rig.ok("stop_run", run_id=run_id)
    rig.idle(rid)
    assert rig.ok("delete_room", room_id=rid)["deleted"]["room_id"] == rid


# ---------------------------------------------------------------- arayuz yapisi (statik)
def test_ui_has_delete_button_confirmation_and_safe_text_handling():
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    assert 'id="delDialog"' in html and 'id="delName"' in html and 'id="delCancel"' in html
    assert "Bu odayı ve tüm tartışma/karar geçmişini silmek istediğinize emin misiniz?" in html
    for text in ('call("delete_room"', "room-del", "Odayı sil: ", "e.stopPropagation()", 'ev === "room_deleted"', "clearRoom()", "Oda seçilmedi"):
        assert text in js, text
    assert '$("delName").textContent = room.name' in js                        # oda adi HTML olarak yorumlanmaz
    assert '$("delCancel").focus()' in js                                      # varsayilan odak Iptal (yanlislikla Enter silmesin)
    assert ".room-del" in css
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML", re.sub(r"/\*.*?\*/", "", js, flags=re.S))
