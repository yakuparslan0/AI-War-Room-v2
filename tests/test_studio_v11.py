"""Canli Studyo v1.1: ChatGPT istasyonu ve kadro disi (devre disi) ajanlar. Mantik Node ile gercekten calistirilir."""
import pytest

from tests.test_studio import NOW, USER, msg, needs_node, node

RUN = {"id": "r1", "status": "running"}


def derive(messages, active):
    arr = "null" if active is None else "new Set(%s)" % list(active)
    return node(f"return S.derive(D.m, D.run, {NOW}, {arr});", {"m": messages, "run": RUN})


@needs_node
def test_chatgpt_station_exists_and_takes_part_in_context_flow():
    d = derive([USER, msg(1, "gemini", "completed", "G", latency=5000), msg(2, "claude", "completed", "C", latency=7000),
                msg(3, "chatgpt", "sending", ago=700)], ["gemini", "claude", "chatgpt"])
    assert set(d["stations"]) == {"user", "gemini", "claude", "chatgpt", "console"}
    assert d["stations"]["chatgpt"]["status"] == "thinking"
    assert d["transfer"] == {"from": "claude", "to": "chatgpt", "reason": "context"}  # bağlam son konuşan ajandan gelir
    assert d["stations"]["claude"]["status"] == "transferring" and d["stations"]["claude"]["target"] == "chatgpt"


@needs_node
def test_inactive_agents_are_disabled_regardless_of_history():
    d = derive([USER, msg(1, "gemini", "completed", "G"), msg(2, "claude", "completed", "C")], ["gemini"])
    assert d["stations"]["gemini"]["status"] == "done"
    assert d["stations"]["claude"]["status"] == "disabled" and d["stations"]["chatgpt"]["status"] == "disabled"
    assert d["stations"]["claude"]["ms"] is None and d["stations"]["claude"]["error"] is None


@needs_node
def test_disabled_agent_never_becomes_active_or_transfer_endpoint():
    # Claude kadro dışı: kuyruktaki mesajı bile aktif sayılmaz; aktarım Gemini -> ChatGPT
    d = derive([USER, msg(1, "gemini", "completed", "G"), msg(2, "claude", "queued", ago=500), msg(3, "chatgpt", "queued", ago=400)],
               ["gemini", "chatgpt"])
    assert d["stations"]["claude"]["status"] == "disabled"
    assert d["transfer"] == {"from": "gemini", "to": "chatgpt", "reason": "context"}
    d = derive([USER, msg(1, "claude", "generating", "yazıyor" * 5)], ["gemini"])
    assert d["transfer"] is None and d["stations"]["claude"]["status"] == "disabled"


@needs_node
def test_roster_none_keeps_all_agents_enabled_and_bubble_for_disabled():
    d = derive([USER, msg(1, "chatgpt", "completed", "X", latency=3000)], None)
    assert d["stations"]["chatgpt"]["status"] == "done" and d["stations"]["claude"]["status"] == "idle"
    out = node("return [S.bubbleText('claude', {status:'disabled'}, 0), S.LABEL.disabled, S.NAME.chatgpt];", {})
    assert out[0] == {"title": "Devre Dışı", "detail": "Turlara katılmıyor"} and out[1] == "Devre Dışı" and out[2] == "ChatGPT İstasyonu"


@needs_node
def test_final_decision_by_chatgpt_flows_to_console():
    base = [USER, msg(1, "gemini", "completed", "G"), msg(2, "chatgpt", "completed", "X"), msg(3, "gemini", "completed", "G2", rnd=2)]
    d = derive(base + [msg(4, "chatgpt", "generating", "Karar taslağı " * 3, rnd=2, kind="final_decision")], ["gemini", "chatgpt"])
    assert d["transfer"] == {"from": "chatgpt", "to": "console", "reason": "result"}
    assert d["stations"]["chatgpt"]["status"] == "answering" and d["stations"]["console"]["status"] == "preparing"


@needs_node
def test_stats_and_summary_work_for_chatgpt():
    ms = [msg(1, "chatgpt", "completed", "A" * 40, latency=2000), msg(2, "chatgpt", "completed", "B" * 60, rnd=2, latency=4000, summary="OZET-X")]
    out = node("return {s: S.stats(D, 'chatgpt'), l: S.lastSummary(D, 'chatgpt')};", ms)
    assert out["s"]["completed"] == 2 and out["s"]["avgMs"] == 3000 and out["s"]["chars"] == 100
    assert out["l"]["text"] == "OZET-X" and out["l"]["meta"] == "Tur 2"
