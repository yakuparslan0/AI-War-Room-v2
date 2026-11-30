"""SQLite (WAL) baglantisi, sema kurulumu ve acilis kurtarmasi."""
from __future__ import annotations

from pathlib import Path

import aiosqlite

DECISIONS_DDL = """CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    run_id TEXT REFERENCES runs(id) ON DELETE SET NULL,
    message_id TEXT REFERENCES messages(id) ON DELETE SET NULL,
    decision_type TEXT NOT NULL DEFAULT 'decision' CHECK (decision_type IN ('decision','goal')),
    category TEXT CHECK (category IS NULL OR category IN
        ('consensus','disagreement','risk','solution','open_question')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (decision_type = 'goal' OR category IS NOT NULL)
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    project_path TEXT,
    workspace_path TEXT,
    shared_context TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS room_agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('gemini','claude','chatgpt')),
    role_name TEXT NOT NULL DEFAULT '',
    system_prompt TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    turn_order INTEGER NOT NULL DEFAULT 0,
    provider_state TEXT NOT NULL DEFAULT 'ready'
        CHECK (provider_state IN ('ready','rate_limited','error')),
    role_key TEXT NOT NULL DEFAULT 'custom'
);
CREATE TABLE IF NOT EXISTS browser_tabs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('gemini','claude','chatgpt')),
    tab_url TEXT,
    tab_title TEXT,
    status TEXT NOT NULL DEFAULT 'needs_rebind'
        CHECK (status IN ('bound','needs_rebind','disconnected')),
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    mode TEXT NOT NULL CHECK (mode IN ('sequential','autonomous','targeted')),
    max_rounds INTEGER NOT NULL DEFAULT 2,
    current_round INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN
        ('running','paused','waiting_for_user','completed','aborted','interrupted','error')),
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    round_number INTEGER NOT NULL DEFAULT 0,
    sender_type TEXT NOT NULL CHECK (sender_type IN ('user','gemini','claude','chatgpt','system')),
    target_agent TEXT,
    raw_content TEXT NOT NULL DEFAULT '',
    summary_content TEXT,
    injected_prompt TEXT,
    status TEXT NOT NULL CHECK (status IN
        ('queued','sending','generating','completed','completion_uncertain',
         'send_uncertain','failed','cancelled','interrupted')),
    error_detail TEXT,
    latency_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    kind TEXT NOT NULL DEFAULT 'normal',
    meeting_summary TEXT,
    implementation_prompt TEXT
);
CREATE INDEX IF NOT EXISTS idx_agents_room ON room_agents(room_id, turn_order);
CREATE INDEX IF NOT EXISTS idx_tabs_room ON browser_tabs(room_id, provider);
CREATE INDEX IF NOT EXISTS idx_runs_room ON runs(room_id);
CREATE INDEX IF NOT EXISTS idx_messages_run ON messages(run_id, created_at);
"""


async def connect(db_path: str | Path) -> aiosqlite.Connection:
    """Baglanti ac: WAL + foreign key + sema kurulumu."""
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(db_path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA foreign_keys=ON")
    await db.executescript(SCHEMA)
    await db.executescript(DECISIONS_DDL)
    await _migrate(db)  # eski 'decisions' tablosu varsa burada yeniden kurulur
    await db.execute("CREATE INDEX IF NOT EXISTS idx_decisions_room ON decisions(room_id)")
    await db.commit()
    return db


async def _migrate(db: aiosqlite.Connection) -> None:
    """Eski veritabanlarini yeni sema ile uyumlu hale getirir (CREATE IF NOT EXISTS sutun eklemez)."""
    async def add_column(table: str, name: str, ddl: str) -> None:
        cur = await db.execute(f"PRAGMA table_info({table})")
        if name not in {r["name"] for r in await cur.fetchall()}:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    await add_column("messages", "kind", "TEXT NOT NULL DEFAULT 'normal'")  # 'normal' | 'final_decision'
    await add_column("messages", "meeting_summary", "TEXT")                  # toplanti balonu icin 2-3 cumle
    await add_column("messages", "implementation_prompt", "TEXT")            # ortak karardan uretilen uygulama promptu
    await add_column("rooms", "workspace_path", "TEXT")                      # yerel proje klasoru
    await add_column("room_agents", "role_key", "TEXT NOT NULL DEFAULT 'custom'")
    # ChatGPT, eski odalarda da bir ajan satirina sahip olsun (pasif; kullanici etkinlestirir)
    await db.execute(
        "INSERT INTO room_agents (room_id, provider, role_name, turn_order, is_active, role_key) "
        "SELECT r.id, 'chatgpt', 'ChatGPT', 2, 0, 'custom' FROM rooms r "
        "WHERE NOT EXISTS (SELECT 1 FROM room_agents a WHERE a.room_id = r.id AND a.provider = 'chatgpt')")

    # decisions: 'goal' tipi (kategorisiz) icin CHECK kisiti gevsetilmeli; SQLite'ta tablo yeniden kurulur.
    cur = await db.execute("PRAGMA table_info(decisions)")
    dcols = {r["name"] for r in await cur.fetchall()}
    if "decision_type" not in dcols:
        await db.execute("DROP INDEX IF EXISTS idx_decisions_room")
        await db.execute("ALTER TABLE decisions RENAME TO decisions_old")
        await db.executescript(DECISIONS_DDL)
        await db.execute(
            "INSERT INTO decisions (id, room_id, run_id, message_id, decision_type, category, content, created_at) "
            "SELECT id, room_id, run_id, message_id, 'decision', category, content, created_at FROM decisions_old")
        await db.execute("DROP TABLE decisions_old")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_decisions_room ON decisions(room_id)")


async def recover_interrupted(db: aiosqlite.Connection) -> dict[str, int]:
    """Acilista yarim kalmis kayitlari 'interrupted' durumuna cek."""
    counts: dict[str, int] = {}
    cur = await db.execute(
        "UPDATE messages SET status='interrupted' "
        "WHERE status IN ('sending','generating')"
    )
    counts["messages"] = cur.rowcount
    cur = await db.execute(
        "UPDATE runs SET status='interrupted', "
        "ended_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE status='running'"
    )
    counts["runs"] = cur.rowcount
    await db.commit()
    return counts
