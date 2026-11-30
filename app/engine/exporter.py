"""Tum tartisma ve karar gecmisini temiz Markdown raporuna donusturur."""
from __future__ import annotations

import re
from datetime import datetime, timezone

import aiosqlite

CATEGORY_TITLES = {
    "consensus": "Uzlaşı",
    "disagreement": "Anlaşmazlık",
    "risk": "Risk",
    "solution": "Çözüm",
    "open_question": "Açık Soru",
}
SENDER_TITLES = {"user": "Kullanıcı", "gemini": "Gemini", "claude": "Claude", "chatgpt": "ChatGPT", "system": "Sistem"}


def safe_filename(name: str) -> str:
    slug = re.sub(r"[^\w\-]+", "_", name, flags=re.UNICODE).strip("_")[:60] or "oda"
    return f"warroom_{slug}.md"


def _fence_for(text: str) -> str:
    """Icerikte ``` varsa daha uzun bir cit kullan (iç içe kod blokları bozulmasın)."""
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    return "`" * max(3, longest + 1)


async def build_markdown(db: aiosqlite.Connection, room_id: int) -> tuple[str, str]:
    cur = await db.execute("SELECT * FROM rooms WHERE id=?", (room_id,))
    room = await cur.fetchone()
    if room is None:
        raise KeyError("oda bulunamadi")
    cur = await db.execute("SELECT * FROM room_agents WHERE room_id=? ORDER BY turn_order, id", (room_id,))
    agents = await cur.fetchall()
    cur = await db.execute("SELECT * FROM runs WHERE room_id=? ORDER BY started_at, rowid", (room_id,))
    runs = await cur.fetchall()
    cur = await db.execute("SELECT * FROM decisions WHERE room_id=? ORDER BY id", (room_id,))
    decisions = [d for d in await cur.fetchall()]

    out: list[str] = [f"# {room['name']}", ""]
    out.append(f"_Dışa aktarım: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}_")
    if room["project_path"]:
        out.append(f"\n**Proje yolu:** `{room['project_path']}`")
    cur = await db.execute(
        "SELECT * FROM messages WHERE room_id=? AND kind='final_decision' AND status='completed' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (room_id,))
    final = await cur.fetchone()
    if final:
        out += ["", "## Ortak Karar (Nihai Çözüm)", "", final["raw_content"].strip(), ""]
    out += ["", "## Ortak proje bağlamı", "", room["shared_context"].strip() or "_(boş)_"]
    goals = [d for d in decisions if d["decision_type"] == "goal"]
    out += ["", "## Hedefler", ""]
    out += [f"- {g['content'].strip()}" for g in goals] or ["_(tanımlı hedef yok)_"]
    out += ["", "## Ajanlar", ""]
    for a in agents:
        state = "aktif" if a["is_active"] else "pasif"
        out.append(f"- **{SENDER_TITLES.get(a['provider'], a['provider'])}** — rol: {a['role_name'] or '—'} ({state}, {a['provider_state']})")
        if a["system_prompt"].strip():
            out.append(f"  - talimat: {a['system_prompt'].strip()}")

    out += ["", "## Tartışma", ""]
    if not runs:
        out.append("_Henüz tartışma yok._")
    for i, run in enumerate(runs, 1):
        out.append(f"### Çalışma {i} — {run['mode']} ({run['status']}), {run['current_round']}/{run['max_rounds']} tur")
        out.append(f"_Başlangıç: {run['started_at']}_\n")
        cur = await db.execute("SELECT * FROM messages WHERE run_id=? ORDER BY created_at, rowid", (run["id"],))
        for m in await cur.fetchall():
            who = SENDER_TITLES.get(m["sender_type"], m["sender_type"])
            if m["sender_type"] == "system":
                out.append(f"> **Sistem:** {m['raw_content'].strip()}\n")
                continue
            head = f"#### {who}" + (" — Ortak Karar (Sentez)" if m["kind"] == "final_decision" else "")
            if m["round_number"]:
                head += f" — Tur {m['round_number']}"
            head += f" `{m['status']}`"
            out.append(head)
            if m["error_detail"]:
                out.append(f"_Not: {m['error_detail']}_")
            out += ["", m["raw_content"].strip() or "_(boş)_", ""]

    out += ["## Kararlar ve riskler", ""]
    if not any(d["decision_type"] == "decision" for d in decisions):
        out.append("_İşaretlenmiş karar yok._")
    for cat, title in CATEGORY_TITLES.items():
        items = [d for d in decisions if d["decision_type"] == "decision" and d["category"] == cat]
        if not items:
            continue
        out += [f"### {title}", ""]
        for d in items:
            body = d["content"].strip()
            fence = _fence_for(body)
            out += [f"- ({d['created_at']})", "", f"{fence}text\n{body}\n{fence}" if "\n" in body or "```" in body else f"  {body}", ""]
    return safe_filename(room["name"]), "\n".join(out).rstrip() + "\n"
