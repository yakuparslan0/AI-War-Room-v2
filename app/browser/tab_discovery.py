"""Sekme tarama ve 3 asamali yeniden eslestirme (rebinding). Liste indeksi ASLA kullanilmaz."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import aiosqlite

PROVIDER_DOMAINS: dict[str, tuple[str, ...]] = {
    "gemini": ("gemini.google.com",),
    "claude": ("claude.ai",),
    "chatgpt": ("chatgpt.com", "chat.openai.com"),
}


@dataclass
class TabInfo:
    url: str
    title: str
    page: Any = None  # playwright Page (testlerde None)


@dataclass
class MatchResult:
    status: str          # bound | needs_rebind | disconnected
    stage: str           # exact | domain_title | first | ambiguous | none
    tab: TabInfo | None = None
    candidates: int = 0


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def candidates_for(provider: str, tabs: list[TabInfo]) -> list[TabInfo]:
    doms = PROVIDER_DOMAINS.get(provider, ())
    return [t for t in tabs if domain_of(t.url) in doms]


def match_tab(provider: str, saved_url: str | None, saved_title: str | None, tabs: list[TabInfo]) -> MatchResult:
    cands = candidates_for(provider, tabs)
    n = len(cands)
    if n == 0:
        return MatchResult("disconnected", "none", None, 0)

    # Asama 1: kayitli URL ile tam eslesme (tek ise)
    if saved_url:
        exact = [t for t in cands if t.url == saved_url]
        if len(exact) == 1:
            return MatchResult("bound", "exact", exact[0], n)
        if len(exact) > 1:
            return MatchResult("needs_rebind", "ambiguous", None, n)

        # Asama 2: URL degismis -> domain (zaten filtrelendi) + baslik eslesmesi
        if saved_title:
            by_title = [t for t in cands if t.title.strip() == saved_title.strip()]
            if len(by_title) == 1:
                return MatchResult("bound", "domain_title", by_title[0], n)
            if len(by_title) > 1:
                return MatchResult("needs_rebind", "ambiguous", None, n)
        # Kayit var ama eslesme yok -> otomatik secim yapma
        return MatchResult("needs_rebind", "ambiguous", None, n)

    # Kayit yok (ilk baglama): tek aday varsa baglanir; birden fazlaysa kullanici secer.
    if n == 1:
        return MatchResult("bound", "first", cands[0], n)
    return MatchResult("needs_rebind", "ambiguous", None, n)  # Asama 3


async def discover_and_update(
    db: aiosqlite.Connection, room_id: int, providers: list[str], tabs: list[TabInfo]
) -> dict[str, MatchResult]:
    """Odadaki her saglayici icin eslestir ve browser_tabs'i guncelle."""
    results: dict[str, MatchResult] = {}
    for provider in providers:
        cur = await db.execute(
            "SELECT id, tab_url, tab_title FROM browser_tabs WHERE room_id=? AND provider=?",
            (room_id, provider),
        )
        row = await cur.fetchone()
        res = match_tab(provider, row["tab_url"] if row else None, row["tab_title"] if row else None, tabs)
        results[provider] = res
        url = res.tab.url if res.tab else (row["tab_url"] if row else None)
        title = res.tab.title if res.tab else (row["tab_title"] if row else None)
        seen = "strftime('%Y-%m-%dT%H:%M:%fZ','now')" if res.tab else "last_seen_at"
        if row:
            await db.execute(
                f"UPDATE browser_tabs SET status=?, tab_url=?, tab_title=?, last_seen_at={seen} WHERE id=?",
                (res.status, url, title, row["id"]),
            )
        else:
            await db.execute(
                "INSERT INTO browser_tabs (room_id, provider, tab_url, tab_title, status, last_seen_at) "
                f"VALUES (?,?,?,?,?, {seen if res.tab else 'NULL'})",
                (room_id, provider, url, title, res.status),
            )
    await db.commit()
    return results


async def confirm_rebind(db: aiosqlite.Connection, room_id: int, provider: str, tab: TabInfo) -> None:
    """Kullanici onayiyla secilen sekmeyi baglar."""
    if domain_of(tab.url) not in PROVIDER_DOMAINS.get(provider, ()):
        raise ValueError(f"{tab.url} {provider} sekmesi degil")
    cur = await db.execute("SELECT id FROM browser_tabs WHERE room_id=? AND provider=?", (room_id, provider))
    row = await cur.fetchone()
    if row:
        await db.execute(
            "UPDATE browser_tabs SET tab_url=?, tab_title=?, status='bound', "
            "last_seen_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (tab.url, tab.title, row["id"]))
    else:
        await db.execute(
            "INSERT INTO browser_tabs (room_id, provider, tab_url, tab_title, status, last_seen_at) "
            "VALUES (?,?,?,?, 'bound', strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
            (room_id, provider, tab.url, tab.title))
    await db.commit()
