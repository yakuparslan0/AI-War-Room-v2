"""Canli Studyo: durum turetme mantigi (Node ile gercekten calistirilir) ve CSP/yapi denetimleri."""
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "static"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node yok")
NOW = 1_800_000_000_000  # sabit "simdi" (ms)


def iso(ms_ago: int) -> str:
    return datetime.fromtimestamp((NOW - ms_ago) / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def msg(i, sender, status, raw="", rnd=1, kind="normal", run="r1", ago=3000, latency=None, err=None, summary=None):
    return {"id": f"m{i}", "run_id": run, "sender_type": sender, "status": status, "raw_content": raw, "round_number": rnd,
            "kind": kind, "created_at": iso(ago), "latency_ms": latency, "error_detail": err, "summary_content": summary}


USER = msg(0, "user", "completed", "Görev metni", rnd=0)


def node(body: str, data):
    code = ("const S=require(process.env.STUDIO);const D=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            f"console.log(JSON.stringify((function(){{{body}}})()));")
    r = subprocess.run([NODE, "-e", code], input=json.dumps(data, ensure_ascii=False), capture_output=True, text=True, encoding="utf-8", timeout=30,
                       env={**os.environ, "STUDIO": str(STATIC / "studio.js")})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


_DEFAULT = object()


def derive(messages, run=_DEFAULT):
    run = {"id": "r1", "status": "running"} if run is _DEFAULT else run
    return node(f"return S.derive(D.m, D.run, {NOW});", {"m": messages, "run": run})


@needs_node
def test_first_agent_thinking_context_flows_from_user():
    d = derive([USER, msg(1, "gemini", "queued", ago=1500)])
    assert d["stations"]["gemini"]["status"] == "thinking"
    assert d["transfer"] == {"from": "user", "to": "gemini", "reason": "context"}
    assert d["stations"]["user"]["status"] == "transferring" and d["stations"]["user"]["target"] == "gemini"
    assert d["stations"]["claude"]["status"] == "idle" and d["stations"]["console"]["status"] == "idle"
    assert d["stations"]["gemini"]["since"] == NOW - 1500


@needs_node
def test_context_handoff_between_agents_marks_source_as_transferring():
    d = derive([USER, msg(1, "gemini", "completed", "G", latency=5200), msg(2, "claude", "sending", ago=800)])
    assert d["transfer"] == {"from": "gemini", "to": "claude", "reason": "context"}
    assert d["stations"]["gemini"]["status"] == "transferring" and d["stations"]["gemini"]["target"] == "claude"
    assert d["stations"]["claude"]["status"] == "thinking"


@needs_node
def test_generating_without_text_is_thinking_with_text_is_answering_and_no_transfer():
    d = derive([USER, msg(1, "gemini", "completed", "G"), msg(2, "claude", "generating", "")])
    assert d["stations"]["claude"]["status"] == "thinking" and d["transfer"]["from"] == "gemini"
    d = derive([USER, msg(1, "gemini", "completed", "G"), msg(2, "claude", "generating", "kısmi metin" * 5)])
    assert d["stations"]["claude"]["status"] == "answering" and d["transfer"] is None
    assert d["stations"]["gemini"]["status"] == "done"


@needs_node
def test_second_round_gemini_receives_claudes_critique():
    d = derive([USER, msg(1, "gemini", "completed", "G1"), msg(2, "claude", "completed", "C1"), msg(3, "gemini", "queued", rnd=2)])
    assert d["transfer"] == {"from": "claude", "to": "gemini", "reason": "context"}
    assert d["stations"]["claude"]["status"] == "transferring" and d["stations"]["gemini"]["status"] == "thinking"


@needs_node
def test_final_decision_synthesis_flow_and_console_states():
    base = [USER, msg(1, "gemini", "completed", "G1"), msg(2, "claude", "completed", "C1"), msg(3, "gemini", "completed", "G2", rnd=2)]
    d = derive(base + [msg(4, "claude", "queued", rnd=2, kind="final_decision")])
    assert d["transfer"] == {"from": "gemini", "to": "claude", "reason": "synthesis"}
    assert d["stations"]["console"]["status"] == "preparing" and d["stations"]["claude"]["final"] is True
    d = derive(base + [msg(4, "claude", "generating", "Nihai karar taslağı", rnd=2, kind="final_decision")])
    assert d["transfer"] == {"from": "claude", "to": "console", "reason": "result"}
    assert d["stations"]["claude"]["status"] == "answering" and d["stations"]["console"]["status"] == "preparing"
    d = derive(base + [msg(4, "claude", "completed", "Nihai karar", rnd=2, kind="final_decision", latency=9000)], {"id": "r1", "status": "completed"})
    assert d["transfer"] is None and d["live"] is False
    assert d["stations"]["console"]["status"] == "done" and d["stations"]["console"]["ms"] == 9000
    assert d["stations"]["claude"]["status"] == "done" and d["stations"]["gemini"]["status"] == "done"


@needs_node
def test_error_states_for_agent_and_console():
    d = derive([USER, msg(1, "gemini", "completed", "G"), msg(2, "claude", "completion_uncertain", err="zaman asimi")],
               {"id": "r1", "status": "waiting_for_user"})
    assert d["stations"]["claude"]["status"] == "error" and d["stations"]["claude"]["error"] == "zaman asimi" and d["live"] is True
    d = derive([USER, msg(1, "claude", "failed", err="x", kind="final_decision")])
    assert d["stations"]["console"]["status"] == "error"


@needs_node
def test_idle_when_nothing_and_only_latest_run_counts():
    d = derive([], None)
    assert all(d["stations"][k]["status"] == "idle" for k in ("user", "gemini", "claude", "console")) and d["transfer"] is None
    old = [msg(1, "gemini", "failed", err="eski", run="r0"), msg(2, "claude", "completed", "eski", run="r0", kind="final_decision")]
    d = derive(old + [msg(3, "gemini", "generating", "yeni yanıt", run="r2")], {"id": "r2", "status": "running"})
    assert d["stations"]["gemini"]["status"] == "answering" and d["stations"]["console"]["status"] == "idle"
    d = derive(old, None)  # calisma yok: son calisma gosterilir
    assert d["runId"] == "r0" and d["stations"]["gemini"]["status"] == "error"


@needs_node
def test_bubble_text_shows_elapsed_chars_and_target():
    out = node("""
      const st = (status, extra) => Object.assign({status, since: null, ms: null, chars: 0, error: null, target: null}, extra);
      return {
        think: S.bubbleText('gemini', st('thinking', {since: %d - 3200}), %d),
        answer: S.bubbleText('claude', st('answering', {since: %d - 12500, chars: 412}), %d),
        xfer: S.bubbleText('gemini', st('transferring', {target: 'claude'}), %d),
        done: S.bubbleText('claude', st('done', {ms: 8100, chars: 900}), %d),
        err: S.bubbleText('claude', st('error', {error: 'x'.repeat(80)}), %d),
        prep: S.bubbleText('console', st('preparing', {since: %d - 1000, chars: 30}), %d),
        idleU: S.bubbleText('user', st('idle'), %d), idleA: S.bubbleText('gemini', st('idle'), %d)};
    """ % ((NOW,) * 2 + (NOW,) * 2 + (NOW,) + (NOW,) + (NOW,) + (NOW,) * 2 + (NOW,) * 2), {})
    assert out["think"] == {"title": "Düşünüyor…", "detail": "3.2 sn"}
    assert out["answer"] == {"title": "Yanıtlıyor…", "detail": "12.5 sn · 412 krk"}
    assert out["xfer"] == {"title": "Aktarılıyor…", "detail": "→ Claude"}
    assert out["done"] == {"title": "Tamamlandı ✓", "detail": "8.1 sn · 900 krk"}
    assert out["err"]["title"] == "Hata ⚠" and len(out["err"]["detail"]) == 34
    assert out["prep"]["title"] == "Ortak karar hazırlanıyor…" and out["prep"]["detail"] == "1.0 sn · 30 krk"
    assert out["idleU"]["title"] == "Görev bekleniyor" and out["idleA"]["title"] == "Hazır"


@needs_node
def test_stats_and_last_summary_for_info_card():
    ms = [USER, msg(9, "user", "completed", "Araya girdim", rnd=1),
          msg(1, "gemini", "completed", "A" * 100, latency=4000, summary="GEM-OZET"), msg(2, "gemini", "completed", "B" * 50, rnd=2, latency=6000),
          msg(3, "gemini", "failed", err="e"), msg(4, "claude", "completed", "FINAL", kind="final_decision", latency=9000),
          msg(5, "claude", "completed", "C" * 700, rnd=1, latency=3000)]
    out = node("return {g: S.stats(D, 'gemini'), c: S.stats(D, 'console'), u: S.stats(D, 'user'),"
               " gs: S.lastSummary(D, 'gemini'), cs: S.lastSummary(D, 'console'), us: S.lastSummary(D, 'user'), cl: S.lastSummary(D, 'claude')};", ms)
    assert out["g"] == {"count": 3, "completed": 2, "errors": 1, "avgMs": 5000, "lastMs": 6000, "chars": 150}
    assert out["c"]["count"] == 1 and out["c"]["lastMs"] == 9000
    assert out["u"] == {"count": 2, "interjects": 1}
    assert out["gs"]["text"] == "B" * 50 and out["gs"]["meta"] == "Tur 2"          # son tamamlanan
    assert out["cs"]["text"] == "FINAL" and out["cs"]["meta"] == "Ortak karar"
    assert out["us"]["text"] == "Görev metni"
    assert len(out["cl"]["text"]) <= 521 and out["cl"]["text"].endswith("…")        # uzun metin kirpilir


# ---------------- yapi / CSP denetimleri ----------------
def test_studio_files_wired_into_page_and_csp_friendly():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "studio.js").read_text(encoding="utf-8")
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    assert 'data-view="studio"' in html and "Canlı Stüdyo" in html
    assert html.index("/static/studio.js") < html.index("/static/app.js")
    code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML|document\.write|\beval\(|new Function|setAttribute\(\s*[\"']style", code)
    assert "https://" not in js and "cdn" not in js.lower() and "<script" not in js and "<canvas" not in js
    assert js.replace("http://www.w3.org/2000/svg", "").count("http://") == 0  # yalniz SVG ad alani
    assert "createElementNS" in js
    for cls in ("s-thinking", "s-answering", "s-transferring", "s-done", "s-error", ".packet", ".ring", ".bubble", ".link.active"):
        assert cls in css, cls
    assert "prefers-reduced-motion" in css and "reduceMotion" in js


@needs_node
@pytest.mark.parametrize("name", ["app.js", "studio.js"])
def test_static_scripts_have_valid_syntax(name):
    r = subprocess.run([NODE, "--check", str(STATIC / name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_large_scale_layout_values_are_applied():
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    assert "font: 17px/1.65" in css                                   # temel yazi
    assert "--col-left: 340px; --col-right: 430px;" in css  # varsayilan sol 340 / sag 430 (splitter ile degisebilir)
    assert "grid-template-columns: var(--col-left) 8px minmax(0, 1fr) 8px var(--col-right)" in css
    assert re.search(r"\.btn \{[^}]*min-height: 42px[^}]*font: 500 15px", css)
    small = re.search(r"\.btn\.small \{([^}]*)\}", css).group(1)
    assert "min-height: 42px" in small and "font-size: 15px" in small
    assert re.search(r"\.composer textarea \{[^}]*min-height: 95px; height: 95px", css)
    assert re.search(r"\.msg-body \{[^}]*font-size: 17px; line-height: 1\.65", css)
    assert re.search(r"\.decision-card \.msg-body \{[^}]*font-size: 17px; line-height: 1\.65", css)


def test_studio_js_served_with_security_headers(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import create_app
    with TestClient(create_app(tmp_path / "s.db", session_token="t"), base_url="http://127.0.0.1:8080") as c:
        r = c.get("/static/studio.js")
        assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]
        assert c.get("/static/studio.js", headers={"host": "evil.com"}).status_code == 400
