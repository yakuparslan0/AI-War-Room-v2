"""v2.0 Gorev & Baglam Mimari: ayristirici, komutlar ve arayuz guvenligi."""
from pathlib import Path

import pytest

from app.commands import CommandHandler, Services
from app.drivers.mock_driver import MockWebDriver
from app.engine.orchestrator import Orchestrator
from app.engine.task_architect import ArchitectParseError, build_meta_prompt, parse_architect_response
from app.models import DriverResult, MessageStatus
from tests.conftest import FAST_CFG, FakeLauncher, make_room

GOOD = """Tamam, plan:
===CONTEXT===
Arduino Nano, 5V, C++.
===GOALS===
- Sensör okumasını doğrula
2) Seri port kaydı ekle
* 
===PROMPT===
Sensör kodunu tasarlayalım.
Önce mimari.
===ROLES===
gemini | architect | Kısa kod ver
claude | critic
chatgpt | Donanım Uzmanı | Voltaj kontrol et
bilinmeyen | architect | yok sayilir
===END===
Teşekkürler"""


def test_parse_full_response():
    p = parse_architect_response(GOOD)
    assert p["context"] == "Arduino Nano, 5V, C++."
    assert p["goals"] == ["Sensör okumasını doğrula", "Seri port kaydı ekle"]
    assert p["prompt"] == "Sensör kodunu tasarlayalım.\nÖnce mimari."
    r = {x["provider"]: x for x in p["roles"]}
    assert set(r) == {"gemini", "claude", "chatgpt"}
    assert r["gemini"]["role_key"] == "architect" and r["gemini"]["system_prompt"] == "Kısa kod ver"
    assert r["claude"]["system_prompt"] == ""
    assert r["chatgpt"]["role_key"] == "custom" and r["chatgpt"]["role_name"] == "Donanım Uzmanı"


def test_parse_custom_explicit_and_markdown_decorated_delimiters():
    p = parse_architect_response("**===CONTEXT===**\nc\n===GOALS===\n- g\n## ===PROMPT===\np\n===ROLES===\nclaude | custom | Tester | dikkatli ol")
    assert p["context"] == "c" and p["prompt"] == "p"
    assert p["roles"][0] == {"provider": "claude", "role_key": "custom", "role_name": "Tester", "system_prompt": "dikkatli ol"}


def test_parse_failure_and_limits():
    with pytest.raises(ArchitectParseError):
        parse_architect_response("hiçbir ayraç yok")
    many = "===CONTEXT===\nc\n===PROMPT===\np\n===GOALS===\n" + "\n".join(f"- g{i}" for i in range(50))
    assert len(parse_architect_response(many)["goals"]) == 12


def test_meta_prompt_has_strict_delimiters_and_request():
    m = build_meta_prompt("  kayak simülatörü yap ")
    for d in ("===CONTEXT===", "===GOALS===", "===PROMPT===", "===ROLES===", "===END==="):
        assert d in m
    assert m.rstrip().endswith("kayak simülatörü yap") and "architect" in m


@pytest.mark.parametrize("wrap", [
    lambda x: x,
    lambda x: "```text\n" + x + "\n```",
    lambda x: "```markdown\n" + x + "\n```\nBitti.",
    lambda x: x.replace("===", "=== "),
    lambda x: x.replace("===CONTEXT===", "**=== CONTEXT ===**").replace("===PROMPT===", "### ===prompt==="),
    lambda x: x.lower(),
])
def test_parse_tolerates_fences_spacing_case(wrap):
    p = parse_architect_response(wrap(GOOD))
    assert p["context"].lower().startswith("arduino nano")
    assert p["goals"][0].lower().startswith("sensör") and len(p["goals"]) == 2
    assert p["prompt"].lower().startswith("sensör kodunu")
    assert len(p["roles"]) == 3
    blob = p["context"] + p["prompt"] + "".join(p["goals"]) + "".join(r["system_prompt"] for r in p["roles"])
    assert "```" not in blob


def test_parse_fenced_inline_delimiters_and_error_has_raw_preview():
    p = parse_architect_response("```text\n===CONTEXT===\nc\n===GOALS===\n- g\n===PROMPT===\np\n===ROLES===\nclaude | critic\n===END===```")
    assert (p["context"], p["prompt"]) == ("c", "p") and p["roles"][0]["role_key"] == "critic"
    with pytest.raises(ArchitectParseError) as e:
        parse_architect_response("Merhaba!\n\nBen   formatı   izlemedim. " + "x" * 400)
    assert "Ham yanıt (ilk 200 karakter): Merhaba! Ben formatı izlemedim." in str(e.value) and len(str(e.value)) < 400


# ---------------- komutlar ----------------
def handler(db, driver=None):
    events = []

    async def bc(event, data):
        events.append((event, data))
    svc = Services(db=db, orch=Orchestrator(db, {}, config=FAST_CFG), browser=None,
                   driver_factory=lambda prov, page: driver, launcher=FakeLauncher())
    return CommandHandler(svc, bc), svc, events


async def bind(db, svc, room, prov="gemini"):
    await db.execute("INSERT INTO browser_tabs (room_id, provider, tab_url, tab_title, status) VALUES (?,?,?,?, 'bound')",
                     (room, prov, "https://x", "t"))
    await db.commit()
    svc.pages[(room, prov)] = object()


async def test_architect_plan_uses_bound_agent_and_parses(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    drv = MockWebDriver("gemini", [GOOD])
    h, svc, _ = handler(db, drv)
    await bind(db, svc, room)
    r = await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "Arduino projesi"})
    assert r["ok"], r
    assert r["data"]["plan"]["goals"][0].startswith("Sensör")
    assert "===ROLES===" in drv.prompts[0] and "Arduino projesi" in drv.prompts[0]
    assert not svc.architect_busy


async def test_architect_plan_errors(db):
    room = await make_room(db)
    h, svc, _ = handler(db, MockWebDriver("gemini", ["format yok"]))
    assert "bağlı değil" in (await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "x"}))["error"]
    await bind(db, svc, room)
    assert not (await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "  "}))["ok"]
    assert not (await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "yok", "request": "x"}))["ok"]
    r = await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "x"})
    assert not r["ok"] and "ayraç" in r["error"] and not svc.architect_busy
    bad = DriverResult(status=MessageStatus.completion_uncertain, text="", error_detail="zaman asimi")
    h2, svc2, _ = handler(db, MockWebDriver("gemini", [bad]))
    await db.execute("DELETE FROM browser_tabs"); await db.commit()
    await bind(db, svc2, room)
    r = await h2.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "x"})
    assert not r["ok"] and "zaman asimi" in r["error"]


async def test_architect_apply_fills_room_and_replaces_old_goals(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    h, _, events = handler(db)
    await h.handle({"cmd": "add_goal", "room_id": room, "content": "Eski hedef"})
    r = await h.handle({"cmd": "architect_apply", "room_id": room, "context": "ctx", "goals": ["Yeni 1", "Yeni 1", "Yeni 2", " "],
                        "roles": [{"provider": "gemini", "role_key": "architect", "system_prompt": "kısa"},
                                  {"provider": "chatgpt", "role_key": "custom", "role_name": "Uzman"}]})
    assert r["ok"], r
    assert (r["data"]["goals_added"], r["data"]["goals_removed"]) == (2, 1)
    cur = await db.execute("SELECT shared_context FROM rooms WHERE id=?", (room,))
    assert (await cur.fetchone())["shared_context"] == "ctx"
    cur = await db.execute("SELECT content FROM decisions WHERE room_id=? AND decision_type='goal' ORDER BY id", (room,))
    assert [x["content"] for x in await cur.fetchall()] == ["Yeni 1", "Yeni 2"]  # eski hedef SILINDI
    ag = {a["provider"]: a for a in r["data"]["agents"]}
    assert ag["gemini"]["role_key"] == "architect" and ag["gemini"]["system_prompt"] == "kısa" and ag["gemini"]["is_active"] == 1
    assert ag["chatgpt"]["role_name"] == "Uzman" and ag["chatgpt"]["is_active"] == 1
    names = [e for e, _ in events]
    assert names.count("decision_removed") == 1 and names.count("decision_added") == 3  # add_goal + 2 yeni


async def test_architect_apply_keeps_other_rooms_goals_and_old_goals_when_new_list_empty(db):
    a, b = await make_room(db), await make_room(db)
    h, _, _ = handler(db)
    await h.handle({"cmd": "add_goal", "room_id": a, "content": "A-hedef"})
    await h.handle({"cmd": "add_goal", "room_id": b, "content": "B-hedef"})
    assert (await h.handle({"cmd": "architect_apply", "room_id": a, "context": "", "goals": ["Yeni"]}))["ok"]
    assert (await h.handle({"cmd": "architect_apply", "room_id": a, "context": "", "goals": []}))["ok"]  # bos liste: silme yok
    cur = await db.execute("SELECT room_id, content FROM decisions WHERE decision_type='goal' ORDER BY id")
    assert sorted((x["room_id"], x["content"]) for x in await cur.fetchall()) == sorted([(a, "Yeni"), (b, "B-hedef")])


async def test_architect_apply_validation(db):
    room = await make_room(db)
    h, _, _ = handler(db)
    for bad in ({"goals": "x"}, {"goals": [1]}, {"roles": [{"provider": "x"}]}, {"roles": [{"provider": "gemini", "role_key": "zzz"}]},
                {"goals": ["g"] * 13}):
        assert not (await h.handle({"cmd": "architect_apply", "room_id": room, "context": "", **bad}))["ok"]
    assert not (await h.handle({"cmd": "architect_apply", "room_id": 999, "context": ""}))["ok"]


# ---------------- arayuz guvenligi ----------------
def test_ui_wired_and_xss_safe():
    root = Path(__file__).parent.parent / "static"
    html, js = (root / "index.html").read_text(encoding="utf-8"), (root / "app.js").read_text(encoding="utf-8")
    assert 'id="btnArchitect"' in html and 'id="architectDialog"' in html and "Teknik Plana Dönüştür" in html
    assert html.index('id="btnArchitect"') < html.index("Ortak Proje Bağlamı")
    assert 'id="archError"' in html and "archError" in js and "$(\"archApply\").disabled = false" in js
    assert "architect_plan" in js and "architect_apply" in js
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


@pytest.mark.parametrize("n", [1, 2, 3, 6])
def test_parse_accepts_one_to_six_equals(n):
    e = "=" * n
    text = f"{e}CONTEXT{e}\nctx\n{e}GOALS{e}\n- g1\n- g2\n{e}PROMPT{e}\nprm\n{e}ROLES{e}\ngemini | architect | x\n{e}END{e}"
    p = parse_architect_response(text)
    assert (p["context"], p["goals"], p["prompt"]) == ("ctx", ["g1", "g2"], "prm")
    assert p["roles"][0]["role_key"] == "architect"


def test_parse_single_equals_fenced_and_spaced():
    p = parse_architect_response("```text\n= CONTEXT =\nc\n=GOALS=\n- g\n**=PROMPT=**\np\n=ROLES=\nclaude | critic\n=END=\n```")
    assert p["context"] == "c" and p["goals"] == ["g"] and p["prompt"] == "p" and p["roles"][0]["provider"] == "claude"


def test_parse_inline_content_on_delimiter_line():
    text = ("=CONTEXT= Amaç: Windows masaüstü uygulaması.\nEk satır.\n=GOALS= - Hedef bir\n- Hedef iki\n"
            "=PROMPT= Mimariyi tasarla.\n=ROLES= gemini | architect | kısa\nclaude | critic\n=END=")
    p = parse_architect_response(text)
    assert p["context"] == "Amaç: Windows masaüstü uygulaması.\nEk satır."
    assert p["goals"] == ["Hedef bir", "Hedef iki"] and p["prompt"] == "Mimariyi tasarla."
    assert [r["provider"] for r in p["roles"]] == ["gemini", "claude"]


@pytest.mark.parametrize("text", [
    "```text\n**=CONTEXT=** Bağlam burada\n=GOALS= - hedef\n=PROMPT= İstem burada\n```",
    "```text =CONTEXT= Bağlam burada\n=GOALS= - hedef\n[PROMPT] İstem burada\n```",
    "===CONTEXT=== Bağlam burada\n===GOALS=== - hedef\n===PROMPT=== İstem burada",
])
def test_parse_inline_content_variants(text):
    p = parse_architect_response(text)
    assert p["context"] == "Bağlam burada" and p["prompt"] == "İstem burada"


def test_prose_line_starting_with_equals_is_not_a_delimiter():
    p = parse_architect_response("===CONTEXT===\nc\n===GOALS===\n- g\n===PROMPT===\n= prompt yaz = demek\n=== Sonuç ===")
    assert p["prompt"].startswith("= prompt yaz = demek")


# ---------------- v2.0.2: tek paragraf / cumle ortasi ayraclar, zorunlu alanlar, temiz sohbet ----------------
ONE_PARA = ("Tamam, işte plan: =CONTEXT= Amaç: Windows masaüstü uygulaması, Python 3.12. =GOALS= - Kurulum sihirbazı yaz - Ayarlar ekranı ekle "
            "- Test yaz =PROMPT= Mimariyi tasarla ve ilk modülleri öner. =ROLES= gemini | architect | kısa kod claude | critic | riskleri bul "
            "chatgpt | researcher | alternatifleri kıyasla =END= Bitti.")


def test_parse_everything_in_one_paragraph():
    p = parse_architect_response(ONE_PARA)
    assert p["context"] == "Amaç: Windows masaüstü uygulaması, Python 3.12."
    assert p["goals"] == ["Kurulum sihirbazı yaz", "Ayarlar ekranı ekle", "Test yaz"]
    assert p["prompt"] == "Mimariyi tasarla ve ilk modülleri öner."
    r = {x["provider"]: x for x in p["roles"]}
    assert set(r) == {"gemini", "claude", "chatgpt"}
    assert r["gemini"]["system_prompt"] == "kısa kod" and r["claude"]["role_key"] == "critic" and r["claude"]["system_prompt"] == "riskleri bul"
    assert r["chatgpt"]["role_key"] == "researcher"


def test_parse_one_paragraph_numbered_goals_decorated_and_fenced():
    text = ("```text\n**=CONTEXT=** ctx metni. **=GOALS=** 1. Birinci hedef 2. İkinci hedef 3) Üçüncü hedef "
            "**=PROMPT=** istem metni. [ROLES] gemini | architect claude | critic =END=\n```")
    p = parse_architect_response(text)
    assert p["context"] == "ctx metni." and p["prompt"] == "istem metni."
    assert p["goals"] == ["Birinci hedef", "İkinci hedef", "Üçüncü hedef"]
    assert [r["provider"] for r in p["roles"]] == ["gemini", "claude"]


def test_midline_delimiter_needs_boundary_and_uppercase():
    # kelime ortasi / kucuk harfli cumle ici '=context=' ayrac DEGILDIR
    text = "=CONTEXT= a=GOALS=b ve x == prompt == y. =GOALS= - g =PROMPT= p"
    p = parse_architect_response(text)
    assert p["context"] == "a=GOALS=b ve x == prompt == y." and p["goals"] == ["g"] and p["prompt"] == "p"


def test_multiline_goal_with_inner_dash_not_split():
    p = parse_architect_response("=CONTEXT=\nc\n=GOALS=\n- Arduino - Uno kartı kullan\n- İkinci\n=PROMPT=\np")
    assert p["goals"] == ["Arduino - Uno kartı kullan", "İkinci"]


@pytest.mark.parametrize("text,missing,present", [
    ("=CONTEXT= c =PROMPT= p", "GOALS", "CONTEXT, PROMPT"),
    ("=CONTEXT= c =GOALS= - g", "PROMPT", "CONTEXT, GOALS"),
    ("=GOALS= - g =PROMPT= p", "CONTEXT", "GOALS, PROMPT"),
    ("=CONTEXT= =GOALS= - g =PROMPT= p", "CONTEXT", "GOALS"),
    ("=CONTEXT= c =GOALS= =PROMPT= p", "GOALS", "CONTEXT"),
])
def test_missing_required_section_gives_explicit_error(text, missing, present):
    with pytest.raises(ArchitectParseError) as e:
        parse_architect_response(text)
    msg = str(e.value)
    assert f"Plan eksik: {missing}" in msg or f", {missing}" in msg
    assert "Ham yanıt (ilk 200 karakter): " in msg and present in msg


def test_roles_optional_and_meta_prompt_strict_rules():
    p = parse_architect_response("=CONTEXT= c =GOALS= - g =PROMPT= p")
    assert p["roles"] == []
    m = build_meta_prompt("x")
    assert "KATI KONTROL KURALI" in m and "KENDI AYRI SATIRINDA" in m and "ASLA bos birakilmamali" in m


async def test_architect_plan_starts_fresh_chat_before_sending(db):
    room = await make_room(db)
    order = []
    drv = MockWebDriver("gemini", [lambda prompt: (order.append("send"), GOOD)[1]])
    orig = drv.new_chat

    async def new_chat():
        order.append("new_chat")
        return await orig()
    drv.new_chat = new_chat
    h, svc, _ = handler(db, drv)
    await bind(db, svc, room)
    r = await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "x"})
    assert r["ok"] and r["data"]["fresh_chat"] is True
    assert order == ["new_chat", "send"] and drv.new_chats == 1


async def test_architect_plan_continues_when_new_chat_fails(db):
    room = await make_room(db)
    drv = MockWebDriver("gemini", [GOOD])

    async def boom():
        raise RuntimeError("nav")
    drv.new_chat = boom
    h, svc, _ = handler(db, drv)
    await bind(db, svc, room)
    r = await h.handle({"cmd": "architect_plan", "room_id": room, "provider": "gemini", "request": "x"})
    assert r["ok"] and r["data"]["fresh_chat"] is False and drv.prompts


async def test_dom_agent_new_chat_uses_selector_url_and_probe():
    import json as _j
    from app.drivers.chatgpt_driver import ChatGPTDriver
    sel = _j.loads((Path(__file__).parent.parent / "config" / "selectors.json").read_text(encoding="utf-8"))
    for prov in ("gemini", "claude", "chatgpt"):
        assert sel[prov]["new_chat_url"].startswith("https://")

    class P:
        urls = []

        async def new_chat(self, url):
            self.urls.append(url)
            return True
    assert await ChatGPTDriver(P(), sel["chatgpt"]).new_chat() is True and P.urls == ["https://chatgpt.com/"]
    assert await ChatGPTDriver(object(), sel["chatgpt"]).new_chat() is False  # probe desteklemiyorsa
