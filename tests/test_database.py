import aiosqlite
import pytest

from app import database


async def test_tables_and_provider_state_column(db):
    cur = await db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    names = {r["name"] for r in await cur.fetchall()}
    assert {"rooms", "room_agents", "browser_tabs", "runs", "messages", "decisions"} <= names
    cur = await db.execute("PRAGMA table_info(room_agents)")
    assert "provider_state" in {r["name"] for r in await cur.fetchall()}


async def test_wal_mode_on_file_db(tmp_path):
    conn = await database.connect(tmp_path / "w.db")
    cur = await conn.execute("PRAGMA journal_mode")
    assert (await cur.fetchone())[0] == "wal"
    await conn.close()


async def test_send_uncertain_and_invalid_status(db):
    await db.execute("INSERT INTO rooms (name) VALUES ('r')")
    await db.execute("INSERT INTO runs (id, room_id, mode, status) VALUES ('r1',1,'sequential','running')")
    await db.execute("INSERT INTO messages (id, run_id, room_id, sender_type, status) VALUES ('m1','r1',1,'claude','send_uncertain')")
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute("INSERT INTO messages (id, run_id, room_id, sender_type, status) VALUES ('m2','r1',1,'claude','bogus')")


async def test_foreign_keys_enforced(db):
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute("INSERT INTO runs (id, room_id, mode, status) VALUES ('x',999,'sequential','running')")


async def test_startup_recovery(db):
    await db.execute("INSERT INTO rooms (name) VALUES ('r')")
    await db.execute("INSERT INTO runs (id, room_id, mode, status) VALUES ('r1',1,'sequential','running')")
    await db.execute("INSERT INTO runs (id, room_id, mode, status) VALUES ('r2',1,'sequential','completed')")
    for mid, st in [("a", "sending"), ("b", "generating"), ("c", "completed")]:
        await db.execute("INSERT INTO messages (id, run_id, room_id, sender_type, status) VALUES (?,?,1,'claude',?)", (mid, "r1", st))
    await db.commit()
    counts = await database.recover_interrupted(db)
    assert counts == {"messages": 2, "runs": 1}
    cur = await db.execute("SELECT id, status FROM messages ORDER BY id")
    assert {r["id"]: r["status"] for r in await cur.fetchall()} == {"a": "interrupted", "b": "interrupted", "c": "completed"}
    cur = await db.execute("SELECT status, ended_at FROM runs WHERE id='r1'")
    r = await cur.fetchone()
    assert r["status"] == "interrupted" and r["ended_at"]
