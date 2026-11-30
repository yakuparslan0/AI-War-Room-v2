"""Gercek capraz tartisma: her ajan istemde digerinin ETIKETLI yanitini alir; rol/isim temizligi; hedefler."""
import aiosqlite
import pytest

from app import database
from app.drivers.mock_driver import MockWebDriver
from app.engine.context_builder import build_agent_prompt
from app.engine.orchestrator import SYNTHESIS_PROMPT
from app.models import DriverResult, MessageStatus, RunMode
from tests.conftest import make_room
from tests.test_orchestrator import orch, rows, run_status

G1, C1, G2, FINAL = "GEMINI-TUR1-ONERI-alfa", "CLAUDE-TUR1-ELESTIRI-beta", "GEMINI-TUR2-GUNCEL-gama", "ORTAK-KARAR-delta"


async def default_roles(db):
    """create_room'un olusturdugu varsayilan rol adlari (Gemini / Claude)."""
    await db.execute("UPDATE room_agents SET role_name = CASE provider WHEN 'gemini' THEN 'Gemini' WHEN 'claude' THEN 'Claude' END")
    await db.commit()


def scripted():
    """Her ajan, sirayla sabit belirteclerle yanit verir (belirteclerin istemlere nasil gectigini izlemek icin)."""
    g = MockWebDriver("gemini", [G1, G2, "GEMINI-TUR3-epsilon"])
    state = {"n": 0}

    def claude_reply(prompt):
        if f"[Yönerge: {SYNTHESIS_PROMPT}]" in prompt:   # sentez adimi: ortak karar
            return FINAL
        state["n"] += 1                                  # normal turlar: C1, CLAUDE-TUR2-zeta, CLAUDE-TUR3-zeta ...
        return C1 if state["n"] == 1 else f"CLAUDE-TUR{state['n']}-zeta"
    c = MockWebDriver("claude", [claude_reply])
    return {"gemini": g, "claude": c}


# ---------------- orkestrator uctan uca ----------------
async def test_agents_really_receive_each_others_labeled_replies(db):
    room = await make_room(db, shared="DONANIM: Arduino Nano")
    await default_roles(db)
    ds = scripted()
    o = orch(db, ds)
    rid = await o.start_run(room, "Sensör okuma mimarisi önerin", RunMode.autonomous, 2)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"
    g1, g2 = ds["gemini"].prompts
    c1, c2, c_syn = ds["claude"].prompts          # Tur 1, Tur 2 (artik sentezci de konusur), sentez

    # Tur 1 - Gemini: yalnizca rol + baglam + gorev; baska ajanin yaniti YOK
    assert g1.startswith("[Rolün: Gemini]")
    assert "[Ortak Proje Bağlamı]\nDONANIM: Arduino Nano" in g1
    assert "[Kullanıcı Görevi]\nSensör okuma mimarisi önerin" in g1
    assert "Yönerge" not in g1 and "[Senin Önceki Yanıtın]" not in g1 and C1 not in g1

    # Tur 1 - Claude: Gemini'nin yaniti ETIKETLI + denetim yonergesi
    assert c1.startswith("[Rolün: Claude]") and "[Rolün: Gemini]" not in c1
    assert f"[Gemini'nin 1. Tur Yanıtı: {G1}]" in c1
    assert "[Yönerge: Gemini'nin yukarıdaki çözümünü teknik açıdan denetle; güçlü yönlerini onayla, eksik bıraktığı "\
           "noktaları ve potansiyel riskleri eleştirerek kendi karşı görüşünü sun.]" in c1
    assert "[Senin Önceki Yanıtın]" not in c1
    assert c1.index("[Kullanıcı Görevi]") < c1.index("[Gemini'nin 1. Tur Yanıtı")  # görev önce, yanıt sonra

    # Tur 2 - Gemini: kendi onceki yaniti + Claude'un elestirisi + yanit yonergesi
    assert g2.startswith("[Rolün: Gemini]")
    assert f"[Senin Önceki Yanıtın]\n{G1}" in g2
    assert f"[Claude'un Eleştirisi: {C1}]" in g2
    assert "[Yönerge: Claude'un eleştirilerine yanıt ver; haklı olduğu noktaları kabul edip tasarımını güncelle, "\
           "katılmadığın noktaları gerekçelendir.]" in g2
    assert g2.index("[Senin Önceki Yanıtın]") < g2.index("[Claude'un Eleştirisi")

    # Tur 2 - Claude: sentezci ajan da Tur 2'de kendi rolune gore gorus bildirir (kendi onceki elestirisi + Gemini'nin GUNCEL yaniti)
    assert c2.startswith("[Rolün: Claude]")
    assert f"[Senin Önceki Yanıtın]\n{C1}" in c2 and f"[Gemini'nin 2. Tur Yanıtı: {G2}]" in c2
    assert "güncellenmiş yanıtını kendi önceki eleştirinle karşılaştır" in c2 and "Nihai Karar & Gerekçe" not in c2

    # Sentez: Gemini T1, Claude T1, Gemini T2, Claude T2 kronolojik ve etiketli + sentez yonergesi
    order = [c_syn.index(x) for x in (f"[Gemini'nin 1. Tur Yanıtı: {G1}]", f"[Claude'un 1. Tur Eleştirisi: {C1}]",
                                       f"[Gemini'nin 2. Tur Yanıtı: {G2}]", "[Claude'un 2. Tur Eleştirisi: CLAUDE-TUR2-zeta]")]
    assert order == sorted(order)
    assert f"[Yönerge: {SYNTHESIS_PROMPT}]" in c_syn
    for sec in ("250 kelimeyi geçmeyen", "Nihai Karar & Gerekçe", "Uygulama Adımları", "Kritik Risk & Önlem"):
        assert sec in c_syn
    assert "Yanıt Biçimi" not in c_syn  # sentez kendi sıkı biçimine sahip; 150-180 kelime kuralı uygulanmaz
    final = await rows(db, "SELECT sender_type, raw_content FROM messages WHERE kind='final_decision'")
    assert final == [{"sender_type": "claude", "raw_content": FINAL}]


async def test_no_role_name_duplication_in_any_prompt(db):
    room = await make_room(db)
    await default_roles(db)
    ds = scripted()
    o = orch(db, ds)
    rid = await o.start_run(room, "x", RunMode.autonomous, 2)
    await o.wait(rid)
    for name, d in ds.items():
        for p in d.prompts:
            assert p.count("[Rolün:") == 1, p                       # her istemde yalniz KENDI rol basligi
            assert "###" not in p and "(gemini," not in p and "(claude," not in p
            other = "Claude" if name == "gemini" else "Gemini"
            assert f"[Rolün: {other}]" not in p


async def test_three_rounds_reviewer_sees_updated_reply_and_own_previous(db):
    room = await make_room(db)
    await default_roles(db)
    ds = scripted()
    o = orch(db, ds)
    rid = await o.start_run(room, "x", RunMode.autonomous, 3)
    await o.wait(rid)
    c2 = ds["claude"].prompts[1]  # Tur 2'de Claude (sentez degil)
    assert f"[Senin Önceki Yanıtın]\n{C1}" in c2
    assert f"[Gemini'nin 2. Tur Yanıtı: {G2}]" in c2
    assert "güncellenmiş yanıtını kendi önceki eleştirinle karşılaştır" in c2
    assert FINAL not in c2  # sentez yanitlari baska istemlere girmez


async def test_user_interjection_and_goals_reach_the_prompts(db):
    room = await make_room(db, shared="KISIT: 5V")
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (?, 'goal', NULL, ?)", (room, "Gecikme < 20 ms"))
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (?, 'goal', NULL, ?)", (room, "Pil ömrü 8 saat"))
    await db.commit()
    ds = scripted()
    ds["gemini"].delay = 0.15
    o = orch(db, ds)
    rid = await o.start_run(room, "x", RunMode.sequential)
    o.interject(rid, "UDP kullanma")
    await o.wait(rid)
    c = ds["claude"].prompts[0]
    assert "[Proje Hedefleri]\n- Gecikme < 20 ms\n- Pil ömrü 8 saat" in c
    assert "[Kullanıcı Müdahalesi: UDP kullanma]" in c
    # hedefler baglamdan ayri bolum; baglam yalniz teknik kisit
    assert "[Ortak Proje Bağlamı]\nKISIT: 5V" in c and "Gecikme" not in c.split("[Proje Hedefleri]")[0]


async def test_uncertain_reply_is_not_leaked_into_other_agents_prompt(db):
    room = await make_room(db)
    unc = DriverResult(status=MessageStatus.completion_uncertain, text="YARIM-SIZINTI")
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": MockWebDriver("gemini", [unc]), "claude": c})
    rid = await o.start_run(room, "x")
    import asyncio
    await asyncio.sleep(0.1)
    o.resume(rid)  # kabul etmeden devam
    await o.wait(rid)
    assert "YARIM-SIZINTI" not in c.prompts[0]
    assert "[Gemini'nin" not in c.prompts[0] and "[Yönerge" not in c.prompts[0]  # aktarilacak yanit olmadigi icin etiket yok


# ---------------- build_agent_prompt birim ----------------
def _hist(*entries):
    return [dict(type="agent", provider=p, round=r, text=t) for p, r, t in entries]


def test_single_agent_has_no_directives_and_custom_role_shown_once():
    p = build_agent_prompt(provider="claude", role_name="Eleştirmen", system_prompt="Hataları bul", shared="", goals=[],
                           user_prompt="  görev  ", history=[], order=["claude"])
    assert p.startswith("[Rolün: Eleştirmen]\nHataları bul\n\n[Kullanıcı Görevi]\ngörev")
    assert p.endswith("[Yanıt Biçimi: Yanıtını en fazla 150-180 kelimeyle, doğrudan teknik gerekçeler ve maddeler "
                      "halinde yaz; gereksiz giriş/kapanış cümleleri kurma.]")
    assert "[Yönerge" not in p


def test_first_agent_without_own_reply_but_with_others():
    p = build_agent_prompt(provider="gemini", role_name="", system_prompt="", shared="", goals=[], user_prompt="g",
                           history=_hist(("claude", 1, "ELESTIRI")), order=["gemini", "claude"])
    assert "[Claude'un Eleştirisi: ELESTIRI]" in p and "yukarıdaki yanıtını değerlendir" in p


def test_own_reply_without_others_gets_update_directive():
    p = build_agent_prompt(provider="gemini", role_name="", system_prompt="", shared="", goals=[], user_prompt="g",
                           history=_hist(("gemini", 1, "BEN")), order=["gemini", "claude"])
    assert "[Senin Önceki Yanıtın]\nBEN" in p and "Önceki yanıtını gözden geçirip gerekirse güncelle" in p


def test_unknown_provider_possessive_fallback():
    p = build_agent_prompt(provider="b", role_name="", system_prompt="", shared="", goals=[], user_prompt="g",
                           history=_hist(("a", 1, "X")), order=["a", "b"])
    assert "[A'nin 1. Tur Yanıtı: X]" in p


# ---------------- hedefler (decisions.decision_type='goal') ----------------
async def test_goal_rows_allowed_but_decisions_still_require_category(db):
    await db.execute("INSERT INTO rooms (name) VALUES ('r')")
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'goal',NULL,'hedef')")
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'decision','risk','x')")
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'decision',NULL,'x')")
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'tip','risk','x')")
    with pytest.raises(aiosqlite.IntegrityError):
        await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'goal','bilinmeyen','x')")


async def test_old_decisions_table_is_rebuilt_preserving_rows(tmp_path):
    import sqlite3
    f = tmp_path / "old.db"
    con = sqlite3.connect(f)
    con.executescript("""
      CREATE TABLE rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, project_path TEXT,
        shared_context TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT);
      CREATE TABLE decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER NOT NULL, run_id TEXT, message_id TEXT,
        category TEXT NOT NULL CHECK (category IN ('consensus','disagreement','risk','solution','open_question')),
        content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
      CREATE INDEX idx_decisions_room ON decisions(room_id);
      INSERT INTO rooms (name) VALUES ('eski');
      INSERT INTO decisions (room_id, category, content) VALUES (1,'risk','eski risk'),(1,'solution','eski cozum');
    """)
    con.commit()
    con.close()
    db = await database.connect(f)
    db2 = await database.connect(f)  # idempotent
    cur = await db.execute("SELECT id, decision_type, category, content FROM decisions ORDER BY id")
    got = [dict(r) for r in await cur.fetchall()]
    assert got == [{"id": 1, "decision_type": "decision", "category": "risk", "content": "eski risk"},
                   {"id": 2, "decision_type": "decision", "category": "solution", "content": "eski cozum"}]
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (1,'goal',NULL,'yeni hedef')")
    cur = await db.execute("PRAGMA index_list(decisions)")
    assert "idx_decisions_room" in [r["name"] for r in await cur.fetchall()]
    await db.close()
    await db2.close()
