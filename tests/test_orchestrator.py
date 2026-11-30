import asyncio

from app.drivers.mock_driver import MockWebDriver
from app.engine.lock_manager import TabLockManager
from app.engine.orchestrator import CONVERGENCE_NOTE, Orchestrator
from app.models import DriverResult, MessageStatus, RunMode
from tests.conftest import FAST_CFG, make_room


def orch(db, drivers, **kw):
    return Orchestrator(db, drivers, config=kw.pop("config", FAST_CFG), **kw)


async def rows(db, sql, *a):
    cur = await db.execute(sql, a)
    return [dict(r) for r in await cur.fetchall()]


async def run_status(db, rid):
    return (await rows(db, "SELECT * FROM runs WHERE id=?", rid))[0]


async def test_sequential_passes_previous_response(db):
    room = await make_room(db)
    g, c = MockWebDriver("gemini", ["G-cevap"]), MockWebDriver("claude", ["C-cevap"])
    o = orch(db, {"gemini": g, "claude": c})
    rid = await o.start_run(room, "Görev X")
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"
    assert "G-cevap" not in g.prompts[0]
    assert "G-cevap" in c.prompts[0] and "Görev X" in c.prompts[0]
    msgs = await rows(db, "SELECT sender_type, status, raw_content FROM messages WHERE sender_type!='user'")
    assert [m["status"] for m in msgs] == ["completed", "completed"]


async def test_autonomous_default_two_rounds_and_max_clamped(db):
    room = await make_room(db)
    g = MockWebDriver("gemini", [lambda p: f"farklı {len(p)} " + "a" * len(p)])
    c = MockWebDriver("claude", [lambda p: f"başka {len(p)} " + "b" * len(p)])
    o = orch(db, {"gemini": g, "claude": c})
    rid = await o.start_run(room, "t", RunMode.autonomous)
    await o.wait(rid)
    assert len(g.prompts) == 2
    rid2 = await o.start_run(room, "t", RunMode.autonomous, max_rounds=99)
    await o.wait(rid2)
    assert (await run_status(db, rid2))["max_rounds"] == 4


async def test_convergence_stops_early_with_note(db):
    room = await make_room(db)
    o = orch(db, {"gemini": MockWebDriver("gemini", ["aynı yanıt"]), "claude": MockWebDriver("claude", ["aynı yanıt 2"])})
    rid = await o.start_run(room, "t", RunMode.autonomous, max_rounds=4)
    await o.wait(rid)
    run = await run_status(db, rid)
    assert run["status"] == "completed" and run["current_round"] == 2
    notes = await rows(db, "SELECT raw_content FROM messages WHERE sender_type='system'")
    assert notes[0]["raw_content"] == CONVERGENCE_NOTE


async def test_similar_but_novel_does_not_stop(db):
    room = await make_room(db, ("claude",))
    script = ["Aynı gövde metni.\n- madde", "Aynı gövde metni.\n- madde\n- YENİ risk maddesi", "Aynı gövde metni.\n- madde\n- YENİ risk maddesi"]
    o = orch(db, {"claude": MockWebDriver("claude", script)})
    rid = await o.start_run(room, "t", RunMode.autonomous, max_rounds=4)
    await o.wait(rid)
    assert (await run_status(db, rid))["current_round"] == 3  # 3. tur tekrar -> durur


async def test_targeted_only_mentioned_agent(db):
    room = await make_room(db, ("gemini", "claude", "chatgpt"))
    ds = {p: MockWebDriver(p) for p in ("gemini", "claude", "chatgpt")}
    o = orch(db, ds)
    rid = await o.start_run(room, "@claude bunu incele", RunMode.targeted)
    await o.wait(rid)
    assert (len(ds["gemini"].prompts), len(ds["claude"].prompts), len(ds["chatgpt"].prompts)) == (0, 1, 0)


async def test_targeted_without_match_waits_for_user(db):
    room = await make_room(db)
    o = orch(db, {"gemini": MockWebDriver("gemini"), "claude": MockWebDriver("claude")})
    rid = await o.start_run(room, "@yok bir şey", RunMode.targeted)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "waiting_for_user"


async def test_completion_uncertain_halts_and_does_not_transfer(db):
    room = await make_room(db)
    unc = DriverResult(status=MessageStatus.completion_uncertain, text="yarım metin")
    g, c = MockWebDriver("gemini", [unc]), MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": g, "claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.1)
    assert (await run_status(db, rid))["status"] == "waiting_for_user"
    assert c.prompts == []
    o.resume(rid)  # kabul etmeden devam: aktarilmaz
    await o.wait(rid)
    assert "yarım metin" not in c.prompts[0]
    st = await rows(db, "SELECT status FROM messages WHERE sender_type='gemini'")
    assert st[0]["status"] == "completion_uncertain"


async def test_uncertain_accepted_by_user_is_transferred(db):
    room = await make_room(db)
    unc = DriverResult(status=MessageStatus.completion_uncertain, text="yarım metin")
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": MockWebDriver("gemini", [unc]), "claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.1)
    o.resume(rid, accept_uncertain=True)
    await o.wait(rid)
    assert "yarım metin" in c.prompts[0]


async def test_send_uncertain_never_transferred_even_if_accepted(db):
    room = await make_room(db)
    unc = DriverResult(status=MessageStatus.send_uncertain, text="BELIRSIZ-METIN-ZZ")
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": MockWebDriver("gemini", [unc]), "claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.1)
    assert (await run_status(db, rid))["status"] == "waiting_for_user"
    o.resume(rid, accept_uncertain=True)
    await o.wait(rid)
    assert len(c.prompts) == 1  # sonraki ajan çalıştı
    assert "BELIRSIZ-METIN-ZZ" not in c.prompts[0]
    assert "Tartışma geçmişi" not in c.prompts[0]  # hiçbir şey aktarılmadı
    st = await rows(db, "SELECT status FROM messages WHERE sender_type='gemini'")
    assert st[0]["status"] == "send_uncertain"


async def test_rate_limited_no_retry_and_agent_state(db):
    room = await make_room(db)
    rl = DriverResult(status=MessageStatus.failed, rate_limited=True, error_detail="quota")
    g, c = MockWebDriver("gemini", [rl]), MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": g, "claude": c})
    rid = await o.start_run(room, "t", RunMode.autonomous, max_rounds=3)
    await o.wait(rid)
    assert len(g.prompts) == 1  # tekrar denenmedi, sonraki turlarda atlandi
    st = await rows(db, "SELECT provider_state FROM room_agents WHERE provider='gemini'")
    assert st[0]["provider_state"] == "rate_limited"


async def test_blocked_waits_then_retries_same_turn(db):
    room = await make_room(db, ("claude",))
    blk = DriverResult(status=MessageStatus.failed, blocked=True, error_detail="CAPTCHA")
    c = MockWebDriver("claude", [blk, "tamam"])
    o = orch(db, {"claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.1)
    assert (await run_status(db, rid))["status"] == "waiting_for_user"
    o.resume(rid)
    await o.wait(rid)
    assert len(c.prompts) == 2 and (await run_status(db, rid))["status"] == "completed"


async def test_cooldown_applied_between_same_provider_calls(db):
    room = await make_room(db, ("claude",))
    t = [0.0]
    slept = []

    async def fake_sleep(s):
        slept.append(s)
        t[0] += s

    cfg = {"defaults": {"cooldown_seconds": 5, "timeout_seconds": 5, "max_transfer_chars": 4000}, "providers": {}}
    c = MockWebDriver("claude", [lambda p: "x" + str(len(p)) * 50, lambda p: "y" * 80 + str(len(p))])
    o = Orchestrator(db, {"claude": c}, config=cfg, sleep=fake_sleep, clock=lambda: t[0])
    rid = await o.start_run(room, "t", RunMode.autonomous, max_rounds=2)
    await o.wait(rid)
    assert slept == [5.0]


async def test_pause_resume_and_interject(db):
    room = await make_room(db)
    g = MockWebDriver("gemini", ["G"], delay=0.05)
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": g, "claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.01)
    o.pause(rid)
    o.interject(rid, "Dikkat: UDP kullanma")
    await asyncio.sleep(0.2)
    assert (await run_status(db, rid))["status"] == "paused"
    assert c.prompts == []
    o.resume(rid)
    await o.wait(rid)
    assert "UDP kullanma" in c.prompts[0]
    assert (await rows(db, "SELECT 1 FROM messages WHERE sender_type='user' AND raw_content LIKE '%UDP%'"))


async def test_stop_aborts(db):
    room = await make_room(db)
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": MockWebDriver("gemini", ["G"], delay=0.05), "claude": c})
    rid = await o.start_run(room, "t")
    await asyncio.sleep(0.01)
    o.stop(rid)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "aborted" and c.prompts == []


async def test_driver_exception_marks_error(db):
    room = await make_room(db, ("claude",))

    def boom(p):
        raise RuntimeError("dom değişti")

    o = orch(db, {"claude": MockWebDriver("claude", [boom])})
    rid = await o.start_run(room, "t")
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "error"
    m = await rows(db, "SELECT status, error_detail FROM messages WHERE sender_type='claude'")
    assert m[0]["status"] == "failed" and "dom değişti" in m[0]["error_detail"]


async def test_raw_kept_full_and_summary_limited(db):
    room = await make_room(db, ("claude",))
    long = "giriş\n\n" + "dolgu " * 2000 + "\n- kritik risk\n```py\nx=1\n```"
    o = orch(db, {"claude": MockWebDriver("claude", [long])})
    rid = await o.start_run(room, "t")
    await o.wait(rid)
    m = (await rows(db, "SELECT raw_content, summary_content FROM messages WHERE sender_type='claude'"))[0]
    assert m["raw_content"] == long
    assert "x=1" in m["summary_content"] and "kritik risk" in m["summary_content"]
    assert len(m["summary_content"]) < len(long)


async def test_same_provider_never_concurrent_across_runs(db):
    room = await make_room(db, ("claude",))
    c = MockWebDriver("claude", ["C"], delay=0.05)
    locks = TabLockManager()
    o = orch(db, {"claude": c}, locks=locks)
    r1 = await o.start_run(room, "a")
    r2 = await o.start_run(room, "b")
    await o.wait(r1)
    await o.wait(r2)
    assert c.max_active == 1


# ---------------- Faz 3.1: otonom sentez / ortak karar / canli akis ----------------
def recorder():
    events = []

    async def bc(event, data):
        events.append((event, data))
    return events, bc


def seq_drivers(order, extra=None):
    """Her cagrida benzersiz (yakinsamayan) yanit uretir ve cagri sirasini kaydeder."""
    def mk(name):
        def reply(p):
            order.append(name)
            return f"{name} yanıt #{len(order)} " + " ".join(f"kelime{len(order)}_{i}" for i in range(30))
        return MockWebDriver(name, [reply])
    return {"gemini": mk("gemini"), "claude": mk("claude")}


async def test_autonomous_two_rounds_then_synthesis_by_claude(db):
    room = await make_room(db)
    order = []
    ds = seq_drivers(order)
    events, bc = recorder()
    o = orch(db, ds, broadcast=bc)
    rid = await o.start_run(room, "Soru?", RunMode.autonomous, 2)
    await o.wait(rid)
    # Tur1: G -> C ; Tur2: G -> C ; sonra Claude'a ozel AYRI sentez adimi
    assert order == ["gemini", "claude", "gemini", "claude", "claude"]
    assert "Nihai Karar & Gerekçe" in ds["claude"].prompts[-1] and "Kritik Risk & Önlem" in ds["claude"].prompts[-1]
    assert "Nihai Karar & Gerekçe" not in ds["claude"].prompts[0]
    assert "gemini yanıt #3" in ds["claude"].prompts[-1]  # tum tartisma sentez istemine dahil
    msgs = await rows(db, "SELECT sender_type, kind, status, round_number FROM messages WHERE sender_type IN ('gemini','claude') ORDER BY created_at, rowid")
    assert [(m["sender_type"], m["kind"]) for m in msgs] == [
        ("gemini", "normal"), ("claude", "normal"), ("gemini", "normal"), ("claude", "normal"), ("claude", "final_decision")]
    assert all(m["status"] == "completed" for m in msgs)
    assert (await run_status(db, rid))["status"] == "completed"
    fin = [d for e, d in events if e == "message" and d["kind"] == "final_decision"]
    assert len(fin) == 1 and fin[0]["sender_type"] == "claude"
    prog = [d for e, d in events if e == "progress"]
    assert prog[0]["step"] == 0 and prog[0]["total"] == 5 and prog[-1]["phase"] == "synthesis"
    assert [p["provider"] for p in prog if p.get("phase") == "agent"] == ["gemini", "claude", "gemini", "claude"]


async def test_every_round_has_all_agents_then_a_separate_synthesis(db):
    room = await make_room(db)
    order = []
    o = orch(db, seq_drivers(order))
    rid = await o.start_run(room, "Soru?", RunMode.autonomous, 3)
    await o.wait(rid)
    assert order == ["gemini", "claude"] * 3 + ["claude"]


async def test_convergence_still_produces_final_decision(db):
    room = await make_room(db)
    ds = {"gemini": MockWebDriver("gemini", ["aynı yanıt"]), "claude": MockWebDriver("claude", ["aynı yanıt 2"])}
    o = orch(db, ds)
    rid = await o.start_run(room, "t", RunMode.autonomous, 4)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"
    fin = await rows(db, "SELECT sender_type FROM messages WHERE kind='final_decision'")
    assert fin == [{"sender_type": "claude"}]
    assert "Nihai Karar & Gerekçe" in ds["claude"].prompts[-1]


async def test_no_synthesis_for_sequential_targeted_or_single_agent(db):
    room = await make_room(db)
    o = orch(db, {"gemini": MockWebDriver("gemini"), "claude": MockWebDriver("claude")})
    rid = await o.start_run(room, "t")
    await o.wait(rid)
    rid2 = await o.start_run(room, "@claude x", RunMode.targeted)
    await o.wait(rid2)
    room2 = await make_room(db, ("claude",))
    o2 = orch(db, {"claude": MockWebDriver("claude", [lambda p: "x" * 5 + str(len(p)), lambda p: "farklı " + p[-40:]])})
    rid3 = await o2.start_run(room2, "t", RunMode.autonomous, 2)
    await o2.wait(rid3)
    assert await rows(db, "SELECT 1 FROM messages WHERE kind='final_decision'") == []


async def test_synthesis_skipped_when_claude_rate_limited(db):
    room = await make_room(db)
    rl = DriverResult(status=MessageStatus.failed, rate_limited=True, error_detail="kota")
    ds = {"gemini": MockWebDriver("gemini", ["G"]), "claude": MockWebDriver("claude", [rl])}
    o = orch(db, ds)
    rid = await o.start_run(room, "t", RunMode.autonomous, 2)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "completed"
    assert len(ds["claude"].prompts) == 1  # tekrar denenmedi, sentez de denenmedi
    notes = await rows(db, "SELECT raw_content FROM messages WHERE sender_type='system'")
    assert any("sentezi atlandı" in n["raw_content"] for n in notes)
    assert await rows(db, "SELECT 1 FROM messages WHERE kind='final_decision' AND status='completed'") == []


async def test_stop_before_synthesis_aborts_without_final_decision(db):
    room = await make_room(db)
    order = []
    ds = seq_drivers(order)
    ds["gemini"].delay = 0.05
    o = orch(db, ds)
    rid = await o.start_run(room, "t", RunMode.autonomous, 2)
    await asyncio.sleep(0.02)
    o.stop(rid)
    await o.wait(rid)
    assert (await run_status(db, rid))["status"] == "aborted"
    assert await rows(db, "SELECT 1 FROM messages WHERE kind='final_decision'") == []


async def test_live_chunks_broadcast_before_final_and_not_persisted(db):
    room = await make_room(db, ("claude",))
    events, bc = recorder()
    o = orch(db, {"claude": MockWebDriver("claude", ["Tam yanıt"], chunks=["Ta", "Tam y"])}, broadcast=bc)
    rid = await o.start_run(room, "t")
    await o.wait(rid)
    ups = [d for e, d in events if e == "message_update" and "raw_content" in d]
    assert [u["raw_content"] for u in ups] == ["Ta", "Tam y", "Tam yanıt"]
    assert [u["status"] for u in ups] == ["generating", "generating", "completed"]
    saved = await rows(db, "SELECT raw_content FROM messages WHERE sender_type='claude'")
    assert saved == [{"raw_content": "Tam yanıt"}]


async def test_completed_with_timeout_note_keeps_note_and_transfers(db):
    room = await make_room(db)
    note = DriverResult(status=MessageStatus.completed, text="Kısmi ama gerçek yanıt", error_detail="zaman asimi (180s): eksik olabilir")
    c = MockWebDriver("claude", ["C"])
    o = orch(db, {"gemini": MockWebDriver("gemini", [note]), "claude": c})
    rid = await o.start_run(room, "t")
    await o.wait(rid)
    assert "Kısmi ama gerçek yanıt" in c.prompts[0]
    g = (await rows(db, "SELECT status, error_detail FROM messages WHERE sender_type='gemini'"))[0]
    assert g["status"] == "completed" and "zaman asimi" in g["error_detail"]
