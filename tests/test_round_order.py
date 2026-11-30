"""Otonom mod sirasi: her turda TUM aktif ajanlar sirayla konusur (son tur dahil); sentez AYRI bir adimdir."""
import pytest

from app.drivers.mock_driver import MockWebDriver
from app.engine.orchestrator import Orchestrator, SYNTHESIS_PROMPT
from app.models import RunMode
from tests.conftest import FAST_CFG, make_room
from tests.test_orchestrator import rows, run_status


def logging_drivers(log, providers=("gemini", "claude", "chatgpt")):
    def mk(name):
        def reply(prompt):
            if f"[Yönerge: {SYNTHESIS_PROMPT}]" in prompt:
                log.append((name, "synthesis"))
                return f"{name.upper()}-KARAR"
            n = sum(1 for p, kind in log if p == name and kind == "turn") + 1
            log.append((name, "turn"))
            return f"{name.upper()}-T{n} " + " ".join(f"{name}{n}_{i}" for i in range(30))
        return MockWebDriver(name, [reply])
    return {p: mk(p) for p in providers}


async def test_user_scenario_three_agents_all_speak_in_round_two_then_synthesis(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    log, events = [], []

    async def bc(event, data):
        events.append((event, data))
    ds = logging_drivers(log)
    o = Orchestrator(db, ds, config=FAST_CFG, broadcast=bc)
    rid = await o.start_run(room, "Soru?", RunMode.autonomous, 2)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"

    # Tur 1: G -> C -> X ; Tur 2: G -> C -> X (Claude artik Tur 2'de de konusur) ; sonra AYRI sentez (Claude)
    assert log == [("gemini", "turn"), ("claude", "turn"), ("chatgpt", "turn"),
                   ("gemini", "turn"), ("claude", "turn"), ("chatgpt", "turn"), ("claude", "synthesis")]
    msgs = await rows(db, "SELECT sender_type, round_number, kind, status FROM messages WHERE sender_type IN ('gemini','claude','chatgpt') ORDER BY created_at, rowid")
    assert [(m["sender_type"], m["round_number"], m["kind"]) for m in msgs] == [
        ("gemini", 1, "normal"), ("claude", 1, "normal"), ("chatgpt", 1, "normal"),
        ("gemini", 2, "normal"), ("claude", 2, "normal"), ("chatgpt", 2, "normal"), ("claude", 2, "final_decision")]
    assert all(m["status"] == "completed" for m in msgs)

    prog = [d for e, d in events if e == "progress"]
    assert prog[0]["total"] == 7 and prog[-1]["phase"] == "synthesis" and prog[-1]["step"] == 7
    assert [(p["step"], p["provider"]) for p in prog if p.get("phase") == "agent"] == [
        (1, "gemini"), (2, "claude"), (3, "chatgpt"), (4, "gemini"), (5, "claude"), (6, "chatgpt")]

    # Tur 2'de Claude, kendi onceki yaniti + digerlerinin ETIKETLI yanitlariyla kendi rolune gore konusur
    c_r2 = ds["claude"].prompts[1]
    assert "[Senin Önceki Yanıtın]\nCLAUDE-T1" in c_r2
    assert "[Gemini'nin 2. Tur Yanıtı: GEMINI-T2" in c_r2 and "[ChatGPT'nin Eleştirisi: CHATGPT-T1" in c_r2
    # ChatGPT Tur 2'de Gemini'nin ve Claude'un GUNCEL yanitlarini gorur
    x_r2 = ds["chatgpt"].prompts[1]
    assert "[Gemini'nin 2. Tur Yanıtı: GEMINI-T2" in x_r2 and "[Claude'un Eleştirisi: CLAUDE-T2" in x_r2
    # sentez: tum konusmalar kronolojik; sentez yanitlari baska istemlere girmez
    syn = ds["claude"].prompts[-1]
    pos = [syn.index(x) for x in ("[Gemini'nin 1. Tur", "[Claude'un 1. Tur", "[ChatGPT'nin 1. Tur", "[Gemini'nin 2. Tur", "[Claude'un 2. Tur", "[ChatGPT'nin 2. Tur")]
    assert pos == sorted(pos)
    assert all("CLAUDE-KARAR" not in p for d in ds.values() for p in d.prompts)


async def test_manager_role_agent_speaks_in_every_round_and_synthesizes_last(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    await db.execute("UPDATE room_agents SET role_key='manager' WHERE provider='chatgpt'")
    await db.commit()
    log = []
    o = Orchestrator(db, logging_drivers(log), config=FAST_CFG)
    rid = await o.start_run(room, "Soru?", RunMode.autonomous, 2)
    await o.wait(rid)
    assert log == [("gemini", "turn"), ("claude", "turn"), ("chatgpt", "turn")] * 2 + [("chatgpt", "synthesis")]
    fin = await rows(db, "SELECT sender_type FROM messages WHERE kind='final_decision'")
    assert fin == [{"sender_type": "chatgpt"}]


async def test_only_active_agents_take_part_in_every_round(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    await db.execute("UPDATE room_agents SET is_active=0 WHERE provider='claude'")
    await db.commit()
    log = []
    o = Orchestrator(db, logging_drivers(log), config=FAST_CFG)
    rid = await o.start_run(room, "Soru?", RunMode.autonomous, 3)
    await o.wait(rid)
    assert [p for p, _ in log if p == "claude"] == []                       # pasif ajan hicbir turda yok
    assert log == [("gemini", "turn"), ("chatgpt", "turn")] * 3 + [("chatgpt", "synthesis")]   # claude yok -> son aktif sentezler


@pytest.mark.parametrize("mode,rounds", [(RunMode.sequential, None), (RunMode.targeted, None)])
async def test_non_autonomous_modes_have_no_synthesis_step(db, mode, rounds):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    log = []
    o = Orchestrator(db, logging_drivers(log), config=FAST_CFG)
    prompt = "@claude bak" if mode == RunMode.targeted else "Soru?"
    rid = await o.start_run(room, prompt, mode, rounds)
    await o.wait(rid)
    assert all(kind == "turn" for _, kind in log)
    assert len(log) == (1 if mode == RunMode.targeted else 3)
    assert await rows(db, "SELECT 1 FROM messages WHERE kind='final_decision'") == []
