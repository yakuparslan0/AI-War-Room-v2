"""v1.1: ChatGPT, dinamik kadro + roller, toplanti ozeti, uygulama promptu, VS Code + Claude Code koprusu."""
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app import database, workspace as ws
from app.drivers.chatgpt_driver import ChatGPTDriver
from app.drivers.factory import create_driver, load_selectors
from app.drivers.mock_driver import MockWebDriver
from app.engine import context_builder as cb
from app.engine.orchestrator import Orchestrator
from app.engine.roles import ROLE_IDS, ROLE_TEMPLATES, badge_short, resolve_role
from app.models import MessageStatus, RunMode
from tests.conftest import FAST_CFG, FakeLauncher, make_room
from tests.test_integration import HDR, TOKEN, new_room, rig  # noqa: F401  (rig fixture)
from tests.test_orchestrator import orch, rows, run_status

ROOT = Path(__file__).parent.parent
SELECTORS = load_selectors(ROOT / "config" / "selectors.json")


async def set_agent(db, room, provider, **cols):
    sets = ", ".join(f"{k}=?" for k in cols)
    await db.execute(f"UPDATE room_agents SET {sets} WHERE room_id=? AND provider=?", (*cols.values(), room, provider))
    await db.commit()


# ======================================================================== 1) ChatGPT
def test_chatgpt_selectors_complete_and_driver_wired():
    s = SELECTORS["chatgpt"]
    for key in ("input", "send_button", "stop_button", "loading", "user_message", "assistant_message", "notice",
                "captcha", "rate_limit_text", "blocked_text", "blocked_url_patterns"):
        assert isinstance(s[key], list) and s[key], key
    # canli DOM'da dogrulanan giris kutusu (ProseMirror) ilk sirada; eski #prompt-textarea yalniz yedek
    assert s["input"][0] == "div.ProseMirror[contenteditable='true'][role='textbox']" and "#prompt-textarea" in s["input"][1:]
    assert any("send-button" in x for x in s["send_button"]) and any("stop" in x for x in s["stop_button"])
    assert s["_verified"] == ["input", "send_button", "stop_button", "user_message", "assistant_message"]  # yalniz canli dogrulananlar
    assert s["send_button"][0] == "form button[aria-label='Gönder']" and s["stop_button"][0] == "form button[aria-label='Durdur']"
    assert "bg-user-message" in s["user_message"][0] and "DilResponseRoot" in s["assistant_message"][0]
    assert "diagnose_dom.py --provider chatgpt" in s["_unverified"] and "loading" in s["_unverified"] and "data-message-author-role YOK" in s["_unverified"]

    class P:  # Playwright Page yerine yer tutucu
        url = "https://chatgpt.com/"
    drv = create_driver("chatgpt", P(), SELECTORS, {"defaults": {}, "providers": {}})
    assert isinstance(drv, ChatGPTDriver) and drv.provider == "chatgpt" and drv.stable_seconds == 1.5


async def test_chatgpt_driver_uses_shared_completion_flow():
    from tests.test_drivers import FakeClock, FakeProbe
    clock = FakeClock()

    def upd(p, t):
        if t >= 1:
            p.asst_count = 1
            p.html = "<p>ChatGPT yanıtı <strong>hazır</strong></p>"
    probe = FakeProbe(clock, upd)
    probe._url = "https://chatgpt.com/c/1"
    drv = ChatGPTDriver(probe, SELECTORS["chatgpt"], clock=clock, sleep=clock.sleep, stable_seconds=1.5, poll_interval=0.5)
    r = await drv.send_and_receive("selam", timeout=60)
    assert r.status == MessageStatus.completed and r.text == "ChatGPT yanıtı **hazır**" and probe.sent == 1


def test_tab_discovery_recognizes_chatgpt_domains():
    from app.browser.tab_discovery import TabInfo, match_tab
    assert match_tab("chatgpt", None, None, [TabInfo("https://chatgpt.com/c/1", "x")]).status == "bound"
    assert match_tab("chatgpt", None, None, [TabInfo("https://chat.openai.com/c/1", "x")]).status == "bound"
    assert match_tab("chatgpt", None, None, [TabInfo("https://chatgpt.com.evil.io/", "x")]).status == "disconnected"


# ======================================================================== 2) kadro + roller
def test_role_templates_cover_spec_and_resolve_correctly():
    labels = [t["label"] for t in ROLE_TEMPLATES]
    assert labels == ["Yazılımcı / Mimar", "Eleştirmen / Testçi (QA & Güvenlik)", "Araştırmacı / Analist",
                      "Proje Yöneticisi / Sentezci", "Özel Rol"]
    assert ROLE_IDS == {"architect", "critic", "researcher", "manager", "custom"}
    name, text = resolve_role("architect", "yok sayilir", "EK", "Gemini")
    assert name == "Yazılımcı / Mimar" and text.startswith("Temiz mimari") and text.endswith("\nEK")
    assert resolve_role("custom", "Donanım Uzmanı", "Sadece Arduino", "Claude") == ("Donanım Uzmanı", "Sadece Arduino")
    assert resolve_role("custom", "", "", "Claude") == ("Claude", "")
    assert resolve_role("bilinmeyen", "", "x", "Gemini")[0] == "Gemini"
    assert badge_short("critic", "", "Claude") == "Eleştirmen" and badge_short("custom", "Claude", "Claude") == ""
    assert badge_short("custom", "Mimar X", "Gemini") == "Mimar X"


async def test_role_template_and_custom_text_injected_into_each_agents_prompt(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    await set_agent(db, room, "gemini", role_key="architect", system_prompt="ESKI-EK-1", role_name="x")
    await set_agent(db, room, "claude", role_key="critic", system_prompt="", role_name="x")
    await set_agent(db, room, "chatgpt", role_key="custom", role_name="Donanım Uzmanı", system_prompt="Sadece Arduino", is_active=1)
    ds = {p: MockWebDriver(p, [f"{p}-yanit"]) for p in ("gemini", "claude", "chatgpt")}
    o = orch(db, ds)
    rid = await o.start_run(room, "Görev", RunMode.sequential)
    await o.wait(rid)
    g, c, x = ds["gemini"].prompts[0], ds["claude"].prompts[0], ds["chatgpt"].prompts[0]
    assert g.startswith("[Rolün: Yazılımcı / Mimar]\nTemiz mimari") and "ESKI-EK-1" in g
    assert c.startswith("[Rolün: Eleştirmen / Testçi (QA & Güvenlik)]\nRiskler, kenar durumları")
    assert x.startswith("[Rolün: Donanım Uzmanı]\nSadece Arduino")
    # her istemde yalniz KENDI rol basligi
    assert all(p.count("[Rolün:") == 1 for p in (g, c, x))
    # 3 ajan: ChatGPT hem Gemini'nin hem Claude'un etiketli yanitini gorur
    assert "[Gemini'nin 1. Tur Yanıtı: gemini-yanit]" in x and "[Claude'un Eleştirisi: claude-yanit]" in x


async def test_only_selected_agents_rotate_and_last_active_synthesizes_without_claude(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    await set_agent(db, room, "claude", is_active=0)
    await set_agent(db, room, "chatgpt", is_active=1)
    ds = {"gemini": MockWebDriver("gemini", ["G1", "G2"]), "claude": MockWebDriver("claude", ["C-OLMAMALI"]),
          "chatgpt": MockWebDriver("chatgpt", ["X1", "X2", "SENTEZ-X"])}
    o = orch(db, ds)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"
    assert ds["claude"].prompts == []                                 # pasif ajan atlandi
    assert len(ds["gemini"].prompts) == 2 and len(ds["chatgpt"].prompts) == 3   # Tur1, Tur2 + sentez
    assert "[Gemini'nin 1. Tur Yanıtı: G1]" in ds["chatgpt"].prompts[0]
    fin = await rows(db, "SELECT sender_type, raw_content FROM messages WHERE kind='final_decision'")
    assert fin == [{"sender_type": "chatgpt", "raw_content": "SENTEZ-X"}]  # claude/yönetici yoksa son aktif ajan sentezler
    assert "[Gemini'nin 2. Tur Yanıtı: G2]" in ds["chatgpt"].prompts[1]


async def test_manager_role_agent_is_chosen_as_synthesizer_and_synthesis_uses_manager_role(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    for p in ("gemini", "claude", "chatgpt"):
        await set_agent(db, room, p, is_active=1)
    await set_agent(db, room, "gemini", role_key="manager")
    await set_agent(db, room, "claude", role_key="critic")
    ds = {p: MockWebDriver(p, [f"{p}-t1", f"{p}-t2", f"{p}-t3"]) for p in ("gemini", "claude", "chatgpt")}
    o = orch(db, ds)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    fin = await rows(db, "SELECT sender_type FROM messages WHERE kind='final_decision'")
    assert fin == [{"sender_type": "gemini"}]  # claude olsa da "Sentezci" rolundeki ajan secilir
    synth_prompt = ds["gemini"].prompts[-1]
    assert synth_prompt.startswith("[Rolün: Proje Yöneticisi / Sentezci]\nÖnceliklendir")
    assert "Nihai Karar & Gerekçe" in synth_prompt and "Yanıt Biçimi" not in synth_prompt


async def test_synthesis_ignores_agents_debate_role_and_uses_manager(db):
    room = await make_room(db, ("gemini", "claude"))
    await set_agent(db, room, "claude", role_key="critic")
    ds = {"gemini": MockWebDriver("gemini", ["G"]), "claude": MockWebDriver("claude", ["C1", "KARAR"])}
    o = orch(db, ds)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    assert ds["claude"].prompts[0].startswith("[Rolün: Eleştirmen / Testçi (QA & Güvenlik)]")
    syn = ds["claude"].prompts[-1]
    assert syn.startswith("[Rolün: Proje Yöneticisi / Sentezci]") and "Riskler, kenar durumları" not in syn


# ======================================================================== 3) toplanti ozeti + uygulama promptu
LONG = ("Elbette, size yardımcı olayım! Arduino Nano için HC-SR04 sensörünü 5V hattından besleyin ve Trig pinini D9'a bağlayın. "
        "DİKKAT: servoyu doğrudan Nano'nun 5V pininden beslemek regülatörü ısıtır. Okunabilirlik açısından kod modüler olmalıdır. "
        "Ayrıca genel olarak sistem esnektir ve çeşitli senaryolarda kullanılabilir. Bu bir dolgu cümlesidir ve önemsizdir.\n\n"
        "```cpp\nvoid setup() { Serial.begin(115200); }\n```\n\n- Ölçüm aralığı 60 ms olmalı.\nUmarım işinize yarar. Başarılar dilerim!")


def test_meeting_summary_is_short_keeps_facts_skips_code_and_filler():
    s = cb.build_meeting_summary(LONG)
    assert 0 < len(s) <= 380 and len(re.findall(r"[.!?…](\s|$)", s)) <= 3
    assert "HC-SR04" in s or "DİKKAT" in s or "60 ms" in s
    assert "```" not in s and "Serial.begin" not in s and "Elbette" not in s and "Umarım" not in s and "Başarılar" not in s
    assert cb.build_meeting_summary("") == "" and cb.build_meeting_summary("```py\nx=1\n```") == ""
    assert cb.build_meeting_summary("Tek kısa cümle.") == "Tek kısa cümle."


@pytest.mark.parametrize("text,dec,impl", [
    ("Karar metni\n===UYGULAMA_PROMPTU===\nDosya: a.py", "Karar metni", "Dosya: a.py"),
    ("Karar\n\n**===UYGULAMA_PROMPTU===**\nPrompt", "Karar", "Prompt"),
    ("Karar\n=== uygulama promptu ===\nPrompt", "Karar", "Prompt"),
    ("Sadece karar, işaretçi yok", "Sadece karar, işaretçi yok", None),
    ("Karar\n===UYGULAMA_PROMPTU===\n", "Karar", None),
])
def test_split_decision_variants(text, dec, impl):
    assert cb.split_decision(text) == (dec, impl)


def test_partial_marker_is_hidden_from_live_stream():
    assert cb.decision_part_of_partial("Karar\n===UYGULAMA_PRO") == "Karar"
    assert cb.decision_part_of_partial("Karar\n===") == "Karar"
    assert cb.decision_part_of_partial("Karar\n===UYGULAMA_PROMPTU===\nGizli prompt") == "Karar"
    assert cb.decision_part_of_partial("Karar satırı\nİkinci satır") == "Karar satırı\nİkinci satır"


def test_fallback_implementation_prompt_contains_context_goals_and_rules():
    p = cb.build_fallback_implementation_prompt("KARAR-X", room_name="Kayak", shared="5V Nano", goals=["20 ms altı"])
    for part in ("Proje: Kayak.", "## Teknik Bağlam\n5V Nano", "## Hedefler\n- 20 ms altı", "## Ortak Karar\nKARAR-X", "## Çalışma Kuralları"):
        assert part in p


async def test_final_decision_splits_prompt_stores_it_and_never_streams_it(db):
    room = await make_room(db, ("gemini", "claude"))
    events = []

    async def bc(event, data):
        events.append((event, data))
    final = "**Nihai Karar & Gerekçe**\nKarar.\n===UYGULAMA_PROMPTU===\nDosya oluştur: app.py\n1. test yaz"
    ds = {"gemini": MockWebDriver("gemini", ["G"]),
          "claude": MockWebDriver("claude", ["C1", final], chunks=["Karar.\n===UYGULAMA_PRO", "Karar.\n===UYGULAMA_PROMPTU===\nGIZLI-PROMPT"])}
    o = Orchestrator(db, ds, config=FAST_CFG, broadcast=bc)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    row = (await rows(db, "SELECT id, raw_content, implementation_prompt, meeting_summary, status FROM messages WHERE kind='final_decision'"))[0]
    assert row["status"] == "completed"
    assert row["raw_content"] == "**Nihai Karar & Gerekçe**\nKarar." and "UYGULAMA" not in row["raw_content"]
    assert row["implementation_prompt"] == "Dosya oluştur: app.py\n1. test yaz"
    assert row["meeting_summary"]
    ups = [d for e, d in events if e == "message_update" and d["id"] == row["id"] and "raw_content" in d]
    assert ups and all("UYGULAMA" not in u["raw_content"] and "GIZLI-PROMPT" not in u["raw_content"] for u in ups)
    assert any(u.get("implementation_prompt") == "Dosya oluştur: app.py\n1. test yaz" for u in ups)


async def test_final_without_marker_gets_fallback_implementation_prompt(db):
    room = await make_room(db, ("gemini", "claude"), shared="5V")
    await db.execute("INSERT INTO decisions (room_id, decision_type, category, content) VALUES (?, 'goal', NULL, 'Hedef-1')", (room,))
    await db.commit()
    ds = {"gemini": MockWebDriver("gemini", ["G"]), "claude": MockWebDriver("claude", ["C1", "SADECE-KARAR"])}
    o = orch(db, ds)
    rid = await o.start_run(room, "Soru", RunMode.autonomous, 2)
    await o.wait(rid)
    impl = (await rows(db, "SELECT implementation_prompt FROM messages WHERE kind='final_decision'"))[0]["implementation_prompt"]
    assert "SADECE-KARAR" in impl and "## Hedefler\n- Hedef-1" in impl and "## Teknik Bağlam\n5V" in impl


async def test_synthesis_prompt_asks_for_marker_and_normal_agents_get_summaries(db):
    room = await make_room(db, ("gemini", "claude"))
    ds = {"gemini": MockWebDriver("gemini", [LONG]), "claude": MockWebDriver("claude", ["Kısa eleştiri."])}
    o = orch(db, ds)
    rid = await o.start_run(room, "Soru", RunMode.sequential)
    await o.wait(rid)
    g = (await rows(db, "SELECT meeting_summary, raw_content FROM messages WHERE sender_type='gemini'"))[0]
    assert g["raw_content"] == LONG and 0 < len(g["meeting_summary"]) < 400  # tam kayıt + kısa özet
    from app.engine.orchestrator import SYNTHESIS_PROMPT
    assert "===UYGULAMA_PROMPTU===" in SYNTHESIS_PROMPT and "250 kelimeyi" in SYNTHESIS_PROMPT and "Claude Code" in SYNTHESIS_PROMPT


# ======================================================================== 4) veritabani gecisleri
async def test_old_database_gets_new_columns_and_inactive_chatgpt_agent(tmp_path):
    f = tmp_path / "old.db"
    con = sqlite3.connect(f)
    con.executescript("""
      CREATE TABLE rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, project_path TEXT,
        shared_context TEXT NOT NULL DEFAULT '', created_at TEXT, updated_at TEXT);
      CREATE TABLE room_agents (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER NOT NULL, provider TEXT NOT NULL,
        role_name TEXT NOT NULL DEFAULT '', system_prompt TEXT NOT NULL DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1,
        turn_order INTEGER NOT NULL DEFAULT 0, provider_state TEXT NOT NULL DEFAULT 'ready');
      INSERT INTO rooms (name) VALUES ('a'), ('b');
      INSERT INTO room_agents (room_id, provider, role_name, turn_order) VALUES (1,'gemini','Gemini',0),(1,'claude','Claude',1),
        (2,'gemini','Gemini',0),(2,'claude','Claude',1);
    """)
    con.commit()
    con.close()
    db = await database.connect(f)
    await (await database.connect(f)).close()  # ikinci acilis: idempotent, cift satir yok
    cur = await db.execute("PRAGMA table_info(rooms)")
    assert "workspace_path" in {r["name"] for r in await cur.fetchall()}
    cur = await db.execute("PRAGMA table_info(messages)")
    assert {"meeting_summary", "implementation_prompt", "kind"} <= {r["name"] for r in await cur.fetchall()}
    cur = await db.execute("SELECT room_id, provider, is_active, role_key FROM room_agents ORDER BY room_id, turn_order")
    got = [tuple(r) for r in await cur.fetchall()]
    assert got == [(1, "gemini", 1, "custom"), (1, "claude", 1, "custom"), (1, "chatgpt", 0, "custom"),
                   (2, "gemini", 1, "custom"), (2, "claude", 1, "custom"), (2, "chatgpt", 0, "custom")]
    await db.close()


def test_new_room_defaults_roles_and_roster_via_commands(rig):
    rid = new_room(rig)
    d = rig.ok("get_room", room_id=rid)
    assert [(a["provider"], a["role_key"], a["is_active"]) for a in d["agents"]] == [
        ("gemini", "architect", 1), ("claude", "critic", 1), ("chatgpt", "researcher", 0)]
    assert [t["id"] for t in d["role_templates"]] == ["architect", "critic", "researcher", "manager", "custom"]
    assert d["room"]["workspace_path"] is None


def test_update_agent_role_validation_and_labels(rig):
    rid = new_room(rig)
    a = rig.ok("update_agent_role", room_id=rid, provider="chatgpt", role_key="manager", role_name="yok sayilir",
               system_prompt="Kısa ek", is_active=True)["agent"]
    assert (a["role_key"], a["role_name"], a["system_prompt"], a["is_active"]) == ("manager", "Proje Yöneticisi / Sentezci", "Kısa ek", 1)
    a = rig.ok("update_agent_role", room_id=rid, provider="claude", role_key="custom", role_name="Donanım Uzmanı", is_active=True)["agent"]
    assert a["role_name"] == "Donanım Uzmanı"
    assert "gecersiz rol" in rig.err("update_agent_role", room_id=rid, provider="claude", role_key="hacker")
    assert "cok uzun" in rig.err("update_agent_role", room_id=rid, provider="claude", role_key="custom", system_prompt="x" * 4001)


def test_dynamic_roster_end_to_end_with_chatgpt(rig):
    rid = new_room(rig)
    scan = rig.ok("discover_tabs", room_id=rid)["providers"]
    cid = next(c["tab_id"] for c in scan["claude"]["candidates"] if c["url"].endswith("/aaa"))
    rig.ok("confirm_rebind", room_id=rid, provider="claude", tab_id=cid)
    # ChatGPT sekmesi otomatik taninir; pasif oldugu icin turlara katilmaz
    assert scan["chatgpt"]["status"] == "bound"
    rig.ok("start_run", room_id=rid, prompt="x", mode="sequential")
    rig.idle(rid)
    assert rig.drivers["chatgpt"].prompts == [] and len(rig.drivers["gemini"].prompts) == 1
    # Gemini'yi kapat, ChatGPT'yi ac: yalniz Claude + ChatGPT
    rig.ok("update_agent_role", room_id=rid, provider="gemini", role_key="architect", is_active=False)
    rig.ok("update_agent_role", room_id=rid, provider="chatgpt", role_key="researcher", is_active=True)
    rig.ok("start_run", room_id=rid, prompt="y", mode="sequential")
    rig.idle(rid)
    assert len(rig.drivers["gemini"].prompts) == 1 and len(rig.drivers["claude"].prompts) == 2 and len(rig.drivers["chatgpt"].prompts) == 1
    assert "[Claude'un Eleştirisi" not in rig.drivers["chatgpt"].prompts[0]
    assert "[Rolün: Araştırmacı / Analist]" in rig.drivers["chatgpt"].prompts[0]
    # @chatgpt hedefleme
    rig.ok("start_run", room_id=rid, prompt="@chatgpt sen bak", mode="targeted")
    rig.idle(rid)
    assert len(rig.drivers["chatgpt"].prompts) == 2


def test_active_agents_without_bound_tab_are_rejected_inactive_ones_are_not_required(rig):
    rid = new_room(rig, name="Taranmamis")  # hic sekme taranmadi
    rig.ok("update_agent_role", room_id=rid, provider="chatgpt", role_key="researcher", is_active=True)
    assert "sekmesi bağlı olmayan ajan: gemini, claude, chatgpt" in rig.err("start_run", room_id=rid, prompt="x")
    # yalniz Gemini aktif: yalniz onun sekmesi gerekir
    rig.ok("update_agent_role", room_id=rid, provider="claude", role_key="critic", is_active=False)
    rig.ok("update_agent_role", room_id=rid, provider="chatgpt", role_key="researcher", is_active=False)
    assert "sekmesi bağlı olmayan ajan: gemini" in rig.err("start_run", room_id=rid, prompt="x")


# ======================================================================== 5) calisma alani dogrulama + gorev dosyasi
def test_validate_workspace_accepts_dirs_and_strips_quotes(tmp_path):
    d = tmp_path / "Proje A"
    d.mkdir()
    assert ws.validate_workspace(str(d)) == d.resolve()
    assert ws.validate_workspace(f'"{d}"  ') == d.resolve()
    assert ws.validate_workspace(str(d).replace("\\", "/")) == d.resolve()


def test_validate_workspace_rejections(tmp_path, monkeypatch):
    f = tmp_path / "dosya.txt"
    f.write_text("x")
    sysroot = tmp_path / "Windows"
    (sysroot / "System32").mkdir(parents=True)
    monkeypatch.setenv("SystemRoot", str(sysroot))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    cases = {"": "boş", "   ": "boş", "relative\\path": "mutlak", str(tmp_path / "yok"): "bulunamadı", str(f): "klasör değil",
             tmp_path.anchor: "disk kökü", str(sysroot): "sistem klasörü", str(sysroot / "System32"): "sistem klasörü",
             str(home): "ana klasörünün kendisi", "C:\\" + "a" * 600: "geçersiz", "C:\\x\x00y": "geçersiz"}
    for path, expect in cases.items():
        with pytest.raises(ws.WorkspaceError, match=expect):
            ws.validate_workspace(path)
    with pytest.raises(ws.WorkspaceError):
        ws.validate_workspace(None)  # type: ignore[arg-type]
    sub = home / "Projem"
    sub.mkdir()
    assert ws.validate_workspace(str(sub)) == sub.resolve()  # ana klasörün ALT klasörü serbest


def test_write_task_file_marker_overwrite_and_foreign_backup(tmp_path):
    t = ws.write_task_file(tmp_path, "  Prompt-1\nİkinci satır  ")
    assert t.name == ".warroom_task.md"
    assert t.read_text(encoding="utf-8") == "<!-- warroom-task -->\nPrompt-1\nİkinci satır\n"
    ws.write_task_file(tmp_path, "Prompt-2")  # bize ait dosya: yedek yok, üzerine yazılır
    assert t.read_text(encoding="utf-8").endswith("Prompt-2\n") and not list(tmp_path.glob(".warroom_task.md.bak-*"))
    assert not (tmp_path / ".warroom_task.md.tmp").exists()
    t.write_text("KULLANICININ KENDI NOTU", encoding="utf-8")  # bize ait olmayan dosya
    ws.write_task_file(tmp_path, "Prompt-3")
    backups = list(tmp_path.glob(".warroom_task.md.bak-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "KULLANICININ KENDI NOTU"
    assert t.read_text(encoding="utf-8").endswith("Prompt-3\n")


def test_write_task_file_refuses_symlink(tmp_path):
    target = tmp_path / "gercek.txt"
    target.write_text("dokunma")
    link = tmp_path / ".warroom_task.md"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("sembolik bağ oluşturulamadı (yetki yok)")
    with pytest.raises(ws.WorkspaceError, match="sembolik"):
        ws.write_task_file(tmp_path, "x")
    assert target.read_text() == "dokunma"


def test_run_launch_message_flags_and_warnings(tmp_path):
    fl = FakeLauncher()
    r = ws.run_launch(tmp_path, "PROMPT", fl, open_terminal=False)
    assert r["clipboard_ok"] and r["vscode_ok"] and not r["terminal_ok"] and r["warnings"] == []
    assert "Proje klasörü VS Code'da açıldı" in r["message"] and "uygulama promptu panoya kopyalandı" in r["message"]
    assert ".warroom_task.md oluşturuldu" in r["message"] and "Claude Code paneline Ctrl+V ile yapıştırabilirsiniz" in r["message"]
    assert r["mode"] == "prepare" and fl.sent == []                      # hazirla modu Claude Code'a hicbir sey gondermez
    assert fl.copied == ["PROMPT"] and fl.vscode == [str(tmp_path)] and fl.terminals == []
    fl2 = FakeLauncher()
    fl2.clipboard_ok = fl2.vscode_ok = fl2.terminal_ok = False
    r = ws.run_launch(tmp_path, "P2", fl2, open_terminal=True)
    assert (tmp_path / ".warroom_task.md").read_text(encoding="utf-8").endswith("P2\n")  # dosya yine de yazildi
    assert "KOPYALANAMADI" in r["message"] and "VS Code'da açıldı" not in r["message"] and len(r["warnings"]) == 3
    fl3 = FakeLauncher()
    r = ws.run_launch(tmp_path, "P3", fl3, open_terminal=True)
    assert r["terminal_ok"] and "Yeni terminal penceresinde `claude` hazır" in r["message"] and fl3.terminals == [str(tmp_path)]


# --- gercek Launcher: sureç/pano cagrilari izlenir (hicbir sey gercekten calismaz)
class _Rec:
    def __init__(self):
        self.calls = []

    def run(self, *a, **k):
        self.calls.append(("run", a, k))
        return subprocess.CompletedProcess(a[0], 0, b"", b"")

    def popen(self, *a, **k):
        self.calls.append(("popen", a, k))
        return object()


def test_launcher_copy_uses_powershell_with_utf8_stdin_no_shell(monkeypatch):
    rec = _Rec()
    monkeypatch.setattr(ws, "IS_WIN", True)
    monkeypatch.setattr(ws.subprocess, "run", rec.run)
    assert ws.Launcher().copy("Türkçe ğüşiöç prompt") is True
    kind, args, kw = rec.calls[0]
    cmd = args[0]
    assert cmd[0] == "powershell" and "Set-Clipboard" in cmd[-1] and "InputEncoding" in cmd[-1]
    assert kw["input"] == "Türkçe ğüşiöç prompt".encode("utf-8") and not kw.get("shell")
    assert "Türkçe" not in " ".join(cmd)  # metin komut satırına GÖMÜLMEZ


def test_launcher_open_vscode_list_args_and_cmd_metachar_guard(monkeypatch, tmp_path):
    rec = _Rec()
    monkeypatch.setattr(ws.subprocess, "Popen", rec.popen)
    monkeypatch.setattr(ws, "find_vscode", lambda: r"C:\VS\Code.exe")
    d = tmp_path / "Proje A"
    d.mkdir()
    ok, info = ws.Launcher().open_vscode(d)
    assert ok and rec.calls[0][1][0] == [r"C:\VS\Code.exe", str(d)] and not rec.calls[0][2].get("shell")
    rec.calls.clear()
    monkeypatch.setattr(ws, "find_vscode", lambda: r"C:\VS\bin\code.cmd")
    bad = tmp_path / "a&b"
    bad.mkdir()
    ok, info = ws.Launcher().open_vscode(bad)  # code.cmd + & -> komut enjeksiyonu riski: reddedilir
    assert not ok and "özel karakter" in info and rec.calls == []
    monkeypatch.setattr(ws, "find_vscode", lambda: None)
    assert ws.Launcher().open_vscode(d)[0] is False


def test_launcher_terminal_uses_cwd_and_new_console_and_never_sends_prompt(monkeypatch, tmp_path):
    rec = _Rec()
    monkeypatch.setattr(ws.subprocess, "Popen", rec.popen)
    monkeypatch.setattr(ws, "IS_WIN", True)
    monkeypatch.setattr(ws.shutil, "which", lambda n: r"C:\npm\claude.cmd" if n == "claude" else None)
    ok, _ = ws.Launcher().open_terminal(tmp_path)
    args, kw = rec.calls[0][1][0], rec.calls[0][2]
    assert ok and args == ["cmd.exe", "/k", "claude"] and kw["cwd"] == str(tmp_path) and not kw.get("shell")
    assert kw["creationflags"] == getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    rec.calls.clear()
    monkeypatch.setattr(ws.shutil, "which", lambda n: None)
    ok, info = ws.Launcher().open_terminal(tmp_path)
    assert not ok and "claude CLI bulunamadı" in info and rec.calls == []


def test_find_vscode_env_override_and_install_layout(monkeypatch, tmp_path):
    exe = tmp_path / "Mine.exe"
    exe.write_text("x")
    monkeypatch.setenv("WARROOM_VSCODE", str(exe))
    assert ws.find_vscode() == str(exe)
    monkeypatch.delenv("WARROOM_VSCODE")
    install = tmp_path / "VSCode"
    (install / "bin").mkdir(parents=True)
    (install / "Code.exe").write_text("x")
    (install / "bin" / "code.cmd").write_text("x")
    monkeypatch.setattr(ws.shutil, "which", lambda n: str(install / "bin" / "code.cmd") if n == "code" else None)
    assert ws.find_vscode() == str((install / "Code.exe").resolve())  # <kurulum>/bin/code.cmd -> <kurulum>/Code.exe


# ======================================================================== 6) komutlar (WebSocket)
def make_final(rig, rid, impl="PROMPT-GOVDESI", with_marker=True):
    body = "**Nihai Karar & Gerekçe**\nKarar metni."
    rig.drivers["claude"].script = ["C1", body + (f"\n===UYGULAMA_PROMPTU===\n{impl}" if with_marker else "")]
    rig.bind_all(rid)
    rig.ok("start_run", room_id=rid, prompt="Soru", mode="autonomous", rounds=2)
    return rig.idle(rid)


def test_create_room_workspace_validation_and_persistence(rig, tmp_path):
    assert "bulunamadı" in rig.err("create_room", name="X", workspace_path=str(tmp_path / "yok"))
    rid = new_room(rig, name="Y", workspace_path=str(tmp_path))
    room = rig.ok("get_room", room_id=rid)["room"]
    assert room["workspace_path"] == str(tmp_path.resolve()) and room["project_path"] == str(tmp_path.resolve())


def test_pick_workspace_saves_cancels_and_falls_back(rig, tmp_path):
    rid = new_room(rig)
    rig.launcher.pick_result = str(tmp_path)
    r = rig.ok("pick_workspace", room_id=rid)
    assert r["workspace_path"] == str(tmp_path.resolve())
    assert rig.ok("get_room", room_id=rid)["room"]["workspace_path"] == str(tmp_path.resolve())
    rig.launcher.pick_result = None
    assert rig.ok("pick_workspace", room_id=rid) == {"cancelled": True}
    assert rig.launcher.pick_calls[-1] == str(tmp_path.resolve())  # secici mevcut klasorle acilir
    rig.launcher.pick_error = "klasör seçici kullanılamıyor (tkinter yok olabilir)"
    r = rig.ok("pick_workspace", room_id=rid)
    assert r["unavailable"] is True and "tkinter" in r["message"]
    rig.launcher.pick_error, rig.launcher.pick_result = None, str(tmp_path / "dosya-degil.txt")
    (tmp_path / "dosya-degil.txt").write_text("x")
    assert "klasör değil" in rig.err("pick_workspace", room_id=rid)


def test_set_workspace_validator(rig, tmp_path):
    rid = new_room(rig)
    assert "bulunamadı" in rig.err("set_workspace", room_id=rid, path=str(tmp_path / "yok"))
    assert "mutlak" in rig.err("set_workspace", room_id=rid, path="goreli/yol")
    assert "disk kökü" in rig.err("set_workspace", room_id=rid, path=tmp_path.anchor)
    assert "gerekli" in rig.err("set_workspace", room_id=rid)
    assert rig.ok("set_workspace", room_id=rid, path=str(tmp_path))["workspace_path"] == str(tmp_path.resolve())


def test_launch_requires_workspace_then_prompt_then_succeeds(rig, tmp_path):
    rid = new_room(rig)
    assert rig.ok("launch_implementation", room_id=rid)["needs_workspace"] is True  # klasör yok
    rig.ok("set_workspace", room_id=rid, path=str(tmp_path))
    assert "uygulama promptu yok" in rig.err("launch_implementation", room_id=rid)   # karar yok
    assert "mantiksal" in rig.err("launch_implementation", room_id=rid, open_terminal="evet")
    make_final(rig, rid)
    r = rig.ok("launch_implementation", room_id=rid)
    assert r["clipboard_ok"] and r["vscode_ok"] and not r["terminal_ok"] and r["warnings"] == []
    task = tmp_path / ".warroom_task.md"
    assert task.read_text(encoding="utf-8") == "<!-- warroom-task -->\nPROMPT-GOVDESI\n" and r["task_file"] == str(task.resolve())
    assert rig.launcher.copied == ["PROMPT-GOVDESI"] and rig.launcher.vscode == [str(tmp_path.resolve())]
    assert rig.launcher.terminals == []                       # istenmedikçe terminal açılmaz
    assert "VS Code'da açıldı" in r["message"] and ".warroom_task.md oluşturuldu" in r["message"]
    r = rig.ok("launch_implementation", room_id=rid, open_terminal=True)
    assert r["terminal_ok"] and rig.launcher.terminals == [str(tmp_path.resolve())]


def test_launch_uses_latest_final_decision_and_reports_partial_failures(rig, tmp_path):
    rid = new_room(rig, workspace_path=str(tmp_path))
    make_final(rig, rid, impl="ILK-PROMPT")
    # ikinci çalışma: yeni bir ortak karar üretilir (ajan betiği baştan başlar)
    rig.drivers["claude"].script = ["C1", "Karar 2\n===UYGULAMA_PROMPTU===\nSON-PROMPT"]
    rig.drivers["claude"].prompts.clear()
    rig.ok("start_run", room_id=rid, prompt="Soru 2", mode="autonomous", rounds=2)
    rig.idle(rid)
    rig.launcher.vscode_ok, rig.launcher.clipboard_ok = False, False
    r = rig.ok("launch_implementation", room_id=rid)
    assert (tmp_path / ".warroom_task.md").read_text(encoding="utf-8").endswith("SON-PROMPT\n")  # en son karar
    assert not r["vscode_ok"] and not r["clipboard_ok"] and len(r["warnings"]) == 2 and "KOPYALANAMADI" in r["message"]


def test_launch_when_saved_workspace_disappeared_asks_again(rig, tmp_path):
    d = tmp_path / "gecici"
    d.mkdir()
    rid = new_room(rig, workspace_path=str(d))
    make_final(rig, rid)
    d.rmdir()
    r = rig.ok("launch_implementation", room_id=rid)
    assert r["needs_workspace"] is True and "bulunamadı" in r["reason"]
    assert rig.launcher.vscode == [] and rig.launcher.copied == []   # hiçbir yan etki olmadı


def test_fallback_prompt_is_used_when_model_gives_no_marker(rig, tmp_path):
    rid = new_room(rig, workspace_path=str(tmp_path), shared_context="Arduino Nano 5V")
    make_final(rig, rid, with_marker=False)
    rig.ok("launch_implementation", room_id=rid)
    text = (tmp_path / ".warroom_task.md").read_text(encoding="utf-8")
    assert "Karar metni." in text and "## Teknik Bağlam\nArduino Nano 5V" in text and "## Çalışma Kuralları" in text


def test_open_claude_terminal_command(rig, tmp_path):
    rid = new_room(rig)
    assert rig.ok("open_claude_terminal", room_id=rid)["needs_workspace"] is True
    rig.ok("set_workspace", room_id=rid, path=str(tmp_path))
    assert rig.ok("open_claude_terminal", room_id=rid) == {"terminal_ok": True, "info": "claude"}
    rig.launcher.terminal_ok = False
    r = rig.ok("open_claude_terminal", room_id=rid)
    assert r["terminal_ok"] is False and "claude CLI" in r["info"]


# ======================================================================== 7) arayuz yapisi (statik)
def test_ui_has_meeting_roster_studio_and_launch_pieces():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    studio = (ROOT / "static" / "studio.js").read_text(encoding="utf-8")
    assert 'id="pillChatgpt"' in html and 'value="targeted:chatgpt"' in html and 'id="wsDialog"' in html
    assert "<details open>" in html and "Ajan Ayarları" in html
    for text in ("Detayı Aç", "Detayı Kapat", "Uygulamaya Geçir (VS Code + Claude Code)", "Klasör Değiştir", "Toplantı masası:",
                 "meeting_summary", "implementation_prompt", "role_templates", "update_agent_role", "pick_workspace",
                 "launch_implementation", "Sadece Hazırla & Panoya Kopyala", "VS Code Claude Code'a Doğrudan Gönder", "Devre dışı"):
        assert text in js, text
    assert "Yan Yana" in html and 'chatgpt: { x:' in studio and "disabled" in studio
    assert "@container view (min-width: 1020px)" in css and ".studio-side" in css and ".meet-bubble" in css and ".station.s-disabled" in css
    for forbidden in (r"\.(innerHTML|outerHTML)\b", r"insertAdjacentHTML", r"\beval\("):
        assert not re.search(forbidden, re.sub(r"/\*.*?\*/", "", js, flags=re.S)), forbidden


def test_bat_opens_chatgpt_as_third_tab():
    bat = (ROOT / "baslat.bat").read_text(encoding="utf-8")
    assert '"https://gemini.google.com/app" "https://claude.ai/new" "https://chatgpt.com"' in bat
    bat.encode("ascii")  # cmd icin ASCII
