import random

import pytest

from app.browser.browser_manager import BrowserManager, BrowserUnavailable
from app.browser.tab_discovery import (
    TabInfo, confirm_rebind, discover_and_update, match_tab,
)
from tests.conftest import make_room


def T(url, title="t"):
    return TabInfo(url=url, title=title)


# ---------- eslestirme ----------
def test_stage1_exact_url():
    tabs = [T("https://claude.ai/chat/1", "a"), T("https://claude.ai/chat/2", "b")]
    r = match_tab("claude", "https://claude.ai/chat/2", "x", tabs)
    assert (r.status, r.stage, r.tab.url) == ("bound", "exact", "https://claude.ai/chat/2")


def test_stage2_domain_and_title_when_url_changed():
    tabs = [T("https://claude.ai/chat/NEW", "Proje"), T("https://claude.ai/chat/9", "Baska")]
    r = match_tab("claude", "https://claude.ai/new", "Proje", tabs)
    assert (r.status, r.stage, r.tab.url) == ("bound", "domain_title", "https://claude.ai/chat/NEW")


def test_stage3_multiple_candidates_never_auto_selected():
    tabs = [T("https://claude.ai/chat/1", "A"), T("https://claude.ai/chat/2", "B")]
    r = match_tab("claude", "https://claude.ai/chat/OLD", "OLD", tabs)
    assert r.status == "needs_rebind" and r.tab is None
    r = match_tab("claude", None, None, tabs)  # ilk baglama ama iki aday
    assert r.status == "needs_rebind" and r.tab is None


def test_duplicate_title_or_url_is_ambiguous():
    same_title = [T("https://claude.ai/chat/1", "Ayni"), T("https://claude.ai/chat/2", "Ayni")]
    assert match_tab("claude", "https://claude.ai/x", "Ayni", same_title).status == "needs_rebind"
    same_url = [T("https://claude.ai/chat/1"), T("https://claude.ai/chat/1")]
    assert match_tab("claude", "https://claude.ai/chat/1", "t", same_url).status == "needs_rebind"


def test_saved_but_nothing_matches_single_candidate_still_needs_rebind():
    r = match_tab("claude", "https://claude.ai/chat/OLD", "OLD", [T("https://claude.ai/chat/Z", "Z")])
    assert r.status == "needs_rebind"


def test_first_binding_single_candidate_binds():
    assert match_tab("gemini", None, None, [T("https://gemini.google.com/app", "G")]).status == "bound"


def test_no_candidates_and_other_providers_ignored():
    tabs = [T("https://chatgpt.com/c/1"), T("https://example.com")]
    r = match_tab("claude", "https://claude.ai/x", "x", tabs)
    assert r.status == "disconnected" and r.candidates == 0
    assert match_tab("chatgpt", None, None, tabs).status == "bound"


def test_lookalike_domain_not_matched():
    assert match_tab("claude", None, None, [T("https://claude.ai.evil.com/x"), T("https://notclaude.ai/")]).status == "disconnected"


def test_result_independent_of_list_order():
    tabs = [T(f"https://claude.ai/chat/{i}", f"t{i}") for i in range(6)]
    for _ in range(10):
        random.shuffle(tabs)
        r = match_tab("claude", "https://claude.ai/chat/4", "t4", tabs)
        assert r.tab.url.endswith("/4")


# ---------- DB ----------
async def test_discover_updates_db_and_rebind_flow(db):
    room = await make_room(db)
    tabs = [T("https://claude.ai/chat/1", "A"), T("https://claude.ai/chat/2", "B"), T("https://gemini.google.com/app", "G")]
    res = await discover_and_update(db, room, ["claude", "gemini"], tabs)
    assert res["claude"].status == "needs_rebind" and res["gemini"].status == "bound"
    cur = await db.execute("SELECT provider, status FROM browser_tabs ORDER BY provider")
    assert {r["provider"]: r["status"] for r in await cur.fetchall()} == {"claude": "needs_rebind", "gemini": "bound"}

    await confirm_rebind(db, room, "claude", tabs[1])
    res = await discover_and_update(db, room, ["claude"], list(reversed(tabs)))
    assert res["claude"].stage == "exact" and res["claude"].tab.url.endswith("/2")

    res = await discover_and_update(db, room, ["claude"], [])  # sekme kapandi
    assert res["claude"].status == "disconnected"
    cur = await db.execute("SELECT tab_url, status FROM browser_tabs WHERE provider='claude'")
    row = await cur.fetchone()
    assert row["status"] == "disconnected" and row["tab_url"].endswith("/2")  # kayit korunur


async def test_confirm_rebind_rejects_wrong_provider(db):
    room = await make_room(db)
    with pytest.raises(ValueError):
        await confirm_rebind(db, room, "claude", T("https://chatgpt.com/c/1"))


# ---------- BrowserManager ----------
class FakeHandle:
    def __init__(self, tabs=None):
        self.connected = True
        self._tabs = tabs or []
        self.closed = False
        self.fail_tabs = False

    def is_connected(self):
        return self.connected

    async def tabs(self):
        if self.fail_tabs:
            raise RuntimeError("target closed")
        return self._tabs

    async def close(self):
        self.closed = True


def manager(connector, **kw):
    slept = []

    async def sl(s):
        slept.append(s)

    return BrowserManager(connector=connector, sleep=sl, **kw), slept


async def test_connect_retries_with_exponential_backoff():
    calls = {"n": 0}

    async def conn(url):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionRefusedError
        return FakeHandle()

    m, slept = manager(conn)
    h = await m.ensure_connected()
    assert calls["n"] == 3 and slept == [1.0, 2.0] and m.connected and h is await m.ensure_connected()


async def test_gives_up_with_clear_error():
    async def conn(url):
        raise ConnectionRefusedError

    m, slept = manager(conn, max_attempts=3)
    with pytest.raises(BrowserUnavailable, match="baslat.bat"):
        await m.ensure_connected()
    assert len(slept) == 2


async def test_reconnects_after_disconnect():
    handles = []

    async def conn(url):
        h = FakeHandle([T("https://claude.ai/a")])
        handles.append(h)
        return h

    m, _ = manager(conn)
    await m.ensure_connected()
    handles[0].connected = False  # Chrome kapandi/koptu
    tabs = await m.list_tabs()
    assert len(handles) == 2 and handles[0].closed and m.reconnect_count == 1 and tabs[0].url.endswith("/a")


async def test_list_tabs_recovers_from_mid_call_failure():
    handles = []

    async def conn(url):
        h = FakeHandle([T("https://claude.ai/a")])
        h.fail_tabs = not handles  # ilk handle hata verir
        handles.append(h)
        return h

    m, _ = manager(conn)
    assert (await m.list_tabs())[0].url.endswith("/a") and len(handles) == 2


async def test_close():
    h = FakeHandle()

    async def conn(url):
        return h

    m, _ = manager(conn)
    await m.ensure_connected()
    await m.close()
    assert h.closed and not m.connected
