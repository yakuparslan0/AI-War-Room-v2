"""VS Code Claude Code'a dogrudan gonderim (Secenek B) ve 'Sadece Hazirla' (Secenek A)."""
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import pytest

from app import workspace as ws
from tests.conftest import FakeLauncher
from tests.test_integration import new_room, rig  # noqa: F401  (rig fixture)

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "vscode_claude_send.ps1"
win_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows'a ozgu")


# ======================================================================== URI
def test_uri_roundtrips_prompt_and_contains_only_safe_characters():
    prompt = "Dosyalar: src/sensor.ino\n1. millis() ile ölçüm yaz\n2. \"tırnak\" & <etiket> % 100 ğüşiöçİ\t✓"
    uri, pointer = ws.build_claude_uri(prompt)
    assert pointer is False and uri.startswith("vscode://anthropic.claude-code/open?prompt=")
    assert re.fullmatch(r"[A-Za-z0-9\-_.~%:/?=]+", uri)                          # yalniz guvenli karakterler: kabuk/komut enjeksiyonu yok
    q = parse_qs(urlparse(uri).query, keep_blank_values=True)
    assert q["prompt"] == [prompt.strip()] and unquote(uri.split("prompt=", 1)[1]) == prompt.strip()
    assert "session" not in q


def test_long_prompt_falls_back_to_pointer_prompt_within_uri_limit():
    big = "Çok uzun prompt satırı ğüş. " * 400
    uri, pointer = ws.build_claude_uri(big)
    assert pointer is True and len(uri) <= ws.MAX_URI_LEN
    assert unquote(uri.split("prompt=", 1)[1]) == ws.POINTER_PROMPT and ".warroom_task.md" in ws.POINTER_PROMPT
    # sinirin hemen altindaki prompt tam gonderilir
    ok = "a" * 6900
    uri2, pointer2 = ws.build_claude_uri(ok)
    assert pointer2 is False and unquote(uri2.split("prompt=", 1)[1]) == ok


# ======================================================================== Launcher.send_to_claude_code (sureç cagrilari izlenir)
class _Rec:
    def __init__(self, rc=0, out="GONDERILDI: tamam"):
        self.runs, self.popens, self.rc, self.out = [], [], rc, out

    def run(self, *a, **k):
        self.runs.append((a, k))
        return subprocess.CompletedProcess(a[0], self.rc, self.out, "")

    def popen(self, *a, **k):
        self.popens.append((a, k))
        return object()


def _patch(monkeypatch, tmp_path, rc=0, out="GONDERILDI: tamam", exe=r"C:\VS\Code.exe"):
    rec = _Rec(rc, out)
    monkeypatch.setattr(ws.subprocess, "run", rec.run)
    monkeypatch.setattr(ws.subprocess, "Popen", rec.popen)
    monkeypatch.setattr(ws, "find_vscode", lambda: exe)
    monkeypatch.setattr(ws, "IS_WIN", True)
    proj = tmp_path / "Proje A"
    proj.mkdir(exist_ok=True)
    return rec, proj


def test_send_opens_folder_first_then_runs_hidden_script_with_list_args(monkeypatch, tmp_path):
    rec, proj = _patch(monkeypatch, tmp_path)
    status, info = ws.Launcher().send_to_claude_code(proj, "Prompt ğ 1")
    assert status == "sent" and "GONDERILDI" in info
    assert rec.popens[0][0][0] == [r"C:\VS\Code.exe", str(proj)]                 # once klasor VS Code'da acilir
    (args,), kw = rec.runs[0]
    assert args[:6] == ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
    assert args[6].endswith("vscode_claude_send.ps1")
    flags = dict(zip(args[7::2], args[8::2]))
    assert flags["-Folder"] == str(proj) and flags["-CodeExe"] == r"C:\VS\Code.exe" and flags["-TimeoutSec"] == "40"
    assert flags["-Uri"].startswith("vscode://anthropic.claude-code/open?prompt=") and "-NoEnter" not in args
    assert not kw.get("shell") and kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)  # harici pencere acilmaz
    assert "Prompt" not in " ".join(a for a in args if not a.startswith("vscode://"))                  # metin baska argumana gomulmez


def test_send_without_enter_adds_noenter_and_reports_prefilled(monkeypatch, tmp_path):
    rec, proj = _patch(monkeypatch, tmp_path, out="HAZIR: prompt panele dolduruldu")
    status, _ = ws.Launcher().send_to_claude_code(proj, "P", send_enter=False)
    assert status == "prefilled" and "-NoEnter" in rec.runs[0][0][0]


@pytest.mark.parametrize("rc,status,needle", [
    (4, "failed", "HİÇBİR tuş gönderilmedi"),
    (5, "failed", "açılamadı"),
    (6, "prefilled", "Enter basılmadı"),
    (9, "failed", "kod 9"),
])
def test_send_maps_script_exit_codes(monkeypatch, tmp_path, rc, status, needle):
    _, proj = _patch(monkeypatch, tmp_path, rc=rc)
    st, info = ws.Launcher().send_to_claude_code(proj, "P")
    assert st == status and needle in info


def test_send_fails_safely_without_vscode_script_or_on_timeout(monkeypatch, tmp_path):
    rec, proj = _patch(monkeypatch, tmp_path, exe=None)
    assert ws.Launcher().send_to_claude_code(proj, "P")[0] == "failed" and rec.runs == [] and rec.popens == []
    rec, proj = _patch(monkeypatch, tmp_path, exe=r"C:\VS\bin\code.cmd")                 # yalniz code.cmd: derin baglanti yok
    st, info = ws.Launcher().send_to_claude_code(proj, "P")
    assert st == "failed" and "Code.exe" in info and rec.runs == []
    rec, proj = _patch(monkeypatch, tmp_path)
    monkeypatch.setattr(ws, "SCRIPTS_DIR", tmp_path / "yok")
    assert ws.Launcher().send_to_claude_code(proj, "P")[0] == "failed" and rec.runs == []
    monkeypatch.undo()
    rec, proj = _patch(monkeypatch, tmp_path)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 120)
    monkeypatch.setattr(ws.subprocess, "run", boom)
    st, info = ws.Launcher().send_to_claude_code(proj, "P")
    assert st == "failed" and "çalıştırılamadı" in info


# ======================================================================== run_launch: Secenek A / B
def test_prepare_mode_never_sends_to_claude_and_opens_no_terminal(tmp_path):
    fl = FakeLauncher()
    r = ws.run_launch(tmp_path, "PROMPT", fl, mode="prepare")
    assert fl.sent == [] and fl.terminals == [] and fl.vscode == [str(tmp_path)] and fl.copied == ["PROMPT"]
    assert r["mode"] == "prepare" and r["sent"] is False and r["claude_status"] == ""
    assert (tmp_path / ".warroom_task.md").read_text(encoding="utf-8").endswith("PROMPT\n")
    assert "Claude Code paneline Ctrl+V ile yapıştırabilirsiniz" in r["message"]


def test_send_mode_sent_writes_file_copies_clipboard_as_fallback_and_does_not_open_terminal(tmp_path):
    fl = FakeLauncher()
    r = ws.run_launch(tmp_path, "PROMPT-B", fl, mode="send")
    assert fl.sent == [(str(tmp_path), "PROMPT-B")] and fl.terminals == [] and fl.vscode == []   # VS Code'u send_to_claude_code acar
    assert fl.copied == ["PROMPT-B"] and (tmp_path / ".warroom_task.md").exists()
    assert r["sent"] is True and r["claude_status"] == "sent" and r["vscode_ok"] and r["warnings"] == []
    assert "Claude Code'a gönderildi" in r["message"] and "panoda da duruyor" in r["message"]


def test_send_mode_prefilled_and_failed_messages_keep_the_prompt_recoverable(tmp_path):
    fl = FakeLauncher()
    fl.send_status, fl.send_info = "prefilled", "Gönderimden önce pencere odağı değişti"
    r = ws.run_launch(tmp_path, "P1", fl, mode="send")
    assert r["sent"] is False and r["vscode_ok"] and "Enter'a basarak gönderin" in r["message"] and len(r["warnings"]) == 1
    fl2 = FakeLauncher()
    fl2.send_status, fl2.send_info, fl2.clipboard_ok = "failed", "VS Code penceresi doğrulanamadı; HİÇBİR tuş gönderilmedi", False
    r = ws.run_launch(tmp_path, "P2", fl2, mode="send")
    assert r["sent"] is False and not r["vscode_ok"] and "doğrudan gönderilemedi" in r["message"]
    assert "HİÇBİR tuş gönderilmedi" in r["message"] and "KOPYALANAMADI" in r["message"]
    assert (tmp_path / ".warroom_task.md").read_text(encoding="utf-8").endswith("P2\n")             # prompt yine dosyada


# ======================================================================== WebSocket komutu
def _room_with_decision(rig, tmp_path):
    rid = new_room(rig, workspace_path=str(tmp_path))
    rig.drivers["claude"].script = ["C1", "KARAR\n===UYGULAMA_PROMPTU===\nPROMPT-B"]
    rig.bind_all(rid)
    rig.ok("start_run", room_id=rid, prompt="Soru", mode="autonomous", rounds=2)
    rig.idle(rid)
    return rid


def test_launch_command_modes_and_validation(rig, tmp_path):
    rid = _room_with_decision(rig, tmp_path)
    assert "gecersiz mod" in rig.err("launch_implementation", room_id=rid, mode="hepsi")
    assert "gecersiz mod" in rig.err("launch_implementation", room_id=rid, mode="send; calc")
    assert rig.launcher.sent == [] and rig.launcher.vscode == []                    # gecersiz istek hicbir yan etki yaratmadi
    r = rig.ok("launch_implementation", room_id=rid)                                # varsayilan: hazirla
    assert r["mode"] == "prepare" and rig.launcher.sent == [] and rig.launcher.vscode == [str(tmp_path.resolve())]
    r = rig.ok("launch_implementation", room_id=rid, mode="send")
    assert r["mode"] == "send" and r["sent"] is True
    assert rig.launcher.sent == [(str(tmp_path.resolve()), "PROMPT-B")] and rig.launcher.copied[-1] == "PROMPT-B"
    rig.launcher.send_status, rig.launcher.send_info = "failed", "VS Code penceresi doğrulanamadı"
    r = rig.ok("launch_implementation", room_id=rid, mode="send")
    assert r["sent"] is False and r["claude_status"] == "failed" and "doğrudan gönderilemedi" in r["message"]


def test_send_requires_workspace_and_prompt_before_any_side_effect(rig, tmp_path):
    rid = new_room(rig)
    assert rig.ok("launch_implementation", room_id=rid, mode="send")["needs_workspace"] is True
    rig.ok("set_workspace", room_id=rid, path=str(tmp_path))
    assert "uygulama promptu yok" in rig.err("launch_implementation", room_id=rid, mode="send")
    assert rig.launcher.sent == [] and rig.launcher.vscode == [] and not (tmp_path / ".warroom_task.md").exists()


# ======================================================================== statik denetimler (UI + betik)
def test_ui_shows_two_clear_options_without_terminal_checkbox():
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    assert 'launchImpl("prepare")' in js and 'launchImpl("send")' in js
    assert "Sadece Hazırla & Panoya Kopyala" in js and "VS Code Claude Code'a Doğrudan Gönder" in js
    assert "Uygulamaya Geçir (VS Code + Claude Code)" in js
    assert "klavyeye dokunmayın" in js and "hiçbir tuş gönderilmez" in js and "harici terminal açılmaz" in js
    assert "impl-term" not in js and "Terminalde" not in js and 'type: "checkbox"' not in js[js.index("function implSection"):js.index("function manualWorkspace")]
    assert "state.launching" in js and ".impl-actions" in css
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML", re.sub(r"/\*.*?\*/", "", js, flags=re.S))


def test_send_script_is_ascii_and_safe_by_construction():
    text = SCRIPT.read_text(encoding="ascii")
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    assert code.count("SendWait(") == 1 and "SendWait('{ENTER}')" in code           # tek tus: Enter; metin ASLA tuslarla yazilmaz
    assert "SendKeys]::Send(" not in code and "keybd_event" not in code and "^v" not in code.lower().replace("^verify", "")
    assert '--open-url' in code and "anthropic.claude-code" not in code              # URI disaridan gelir; betik sabit bir hedefe gitmez
    i = {k: code.index(k) for k in ("Test-Foreground $t", "if ($DryRun)", "if ($Uri)", "Start-Sleep -Milliseconds ([int]($SettleSec", "if (-not (Test-Foreground $target))", "SendWait(")}
    assert list(i.values()) == sorted(i.values())                                    # dogrula -> (dry-run) -> URI -> bekle -> YENIDEN dogrula -> Enter
    for exit_code in ("exit 3", "exit 4", "exit 5", "exit 6"):
        assert exit_code in code
    assert "Test-TitleMatch" in code and "OrdinalIgnoreCase" in code and "$TitleSuffix" in code


# ======================================================================== Gercek pencereyle betik testleri (Windows, etkilesimli masaustu)
TK_APP = r'''
import sys, time, tkinter as tk
title, keylog, ready, secs, mode = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4]), sys.argv[5]
root = tk.Tk(); root.title(title); root.geometry("340x120+180+180")
def on_key(e):
    with open(keylog, "a", encoding="utf-8") as f:
        f.write(e.keysym + "\n")
root.bind("<KeyPress>", on_key)
if mode == "hidden":
    root.withdraw()
root.update()
open(ready, "w").write("ok")
t0 = time.time(); end = t0 + secs
while time.time() < end:
    root.update()
    if mode == "hide_after" and time.time() - t0 > 0.9:
        root.withdraw(); mode = "done"
    time.sleep(0.02)
'''
FOLDER = "AI_Test_Klasoru"
TITLE = f"demo.txt - {FOLDER} - Visual Studio Code"


class FakeVSCode:
    """Basliginda 'klasor - Visual Studio Code' gecen, tus olaylarini dosyaya yazan gercek bir pencere (python.exe sahibi)."""

    def __init__(self, tmp_path, mode="normal", title=TITLE, secs=25):
        self.keylog, self.ready = tmp_path / "keys.txt", tmp_path / "ready.txt"
        self.proc = subprocess.Popen([sys.executable, "-c", TK_APP, title, str(self.keylog), str(self.ready), str(secs), mode],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.time() + 15
        while not self.ready.exists() and time.time() < end:
            time.sleep(0.1)
        if not self.ready.exists():
            self.proc.kill()
            pytest.skip("tkinter penceresi acilamadi (etkilesimli masaustu yok)")

    def enters(self):
        """Pencereye ulasan Enter sayisi. (Gercek klavyeden gelen ses/medya tuslari vb. sayilmaz.)"""
        time.sleep(0.5)
        keys = self.keylog.read_text(encoding="utf-8").split() if self.keylog.exists() else []
        return keys.count("Return")

    def close(self):
        self.proc.kill()


def run_script(tmp_path, *extra, folder=None, timeout=60):
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Folder", str(folder or (tmp_path / FOLDER)),
            "-ProcessName", "python", "-SettleSec", "0.4", *extra]
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def skip_if_foreground_lock(r):
    """Bu oturumda Windows on plan kilidi pencereyi one getirtmediyse (guvenli ret) mutlu-yol testini atla."""
    if r.returncode == 4 and "on plana getirilemedi" in r.stdout:
        pytest.skip("on plan kilidi: pencere one getirilemedi (betik guvenle reddetti)")


@pytest.fixture
def fake(tmp_path):
    if os.environ.get("WARROOM_NO_UI_TESTS"):
        pytest.skip("WARROOM_NO_UI_TESTS ayarli")
    made = []

    def make(**kw):
        w = FakeVSCode(tmp_path, **kw)
        made.append(w)
        return w
    yield make
    for w in made:
        w.close()


@win_only
def test_script_dry_run_verifies_foreground_and_sends_no_keys(tmp_path, fake):
    w = fake()
    r = run_script(tmp_path, "-DryRun", "-TimeoutSec", "10")
    skip_if_foreground_lock(r)
    assert r.returncode == 0 and "DRYRUN" in r.stdout, r.stdout + r.stderr
    assert w.enters() == 0


@win_only
def test_script_sends_exactly_one_enter_to_the_verified_window(tmp_path, fake):
    w = fake()
    r = run_script(tmp_path, "-TimeoutSec", "10")
    skip_if_foreground_lock(r)
    assert r.returncode == 0 and "GONDERILDI" in r.stdout, r.stdout + r.stderr
    assert w.enters() == 1                                                           # tam bir Enter, dogru pencereye


@win_only
def test_script_noenter_leaves_prompt_unsent(tmp_path, fake):
    w = fake()
    r = run_script(tmp_path, "-NoEnter", "-TimeoutSec", "10")
    skip_if_foreground_lock(r)
    assert r.returncode == 0 and "HAZIR" in r.stdout and w.enters() == 0


@win_only
@pytest.mark.parametrize("case", ["wrong_folder", "wrong_suffix", "wrong_process", "hidden_window"])
def test_script_sends_nothing_when_target_window_cannot_be_verified(tmp_path, fake, case):
    w = fake(mode="hidden") if case == "hidden_window" else fake()
    folder, proc_name, suffix = tmp_path / FOLDER, "python", "Visual Studio Code"
    if case == "wrong_folder":
        folder = tmp_path / "BASKA_KLASOR"
    if case == "wrong_suffix":
        suffix = "Baska Uygulama"
    if case == "wrong_process":
        proc_name = "notepad_yok"
    args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Folder", str(folder),
            "-ProcessName", proc_name, "-TitleSuffix", suffix, "-SettleSec", "0.4", "-TimeoutSec", "3"]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 4 and "HICBIR tus gonderilmedi" in r.stdout, r.stdout + r.stderr
    assert w.enters() == 0                                                           # hicbir pencereye Enter gitmedi


@win_only
def test_script_does_not_send_if_uri_launch_fails(tmp_path, fake):
    w = fake()
    r = run_script(tmp_path, "-Uri", "vscode://anthropic.claude-code/open?prompt=x", "-CodeExe", str(tmp_path / "yok" / "Code.exe"), "-TimeoutSec", "10")
    skip_if_foreground_lock(r)
    assert r.returncode == 5 and "HATA" in r.stdout and w.enters() == 0


@win_only
def test_script_does_not_send_enter_if_window_loses_focus_before_sending(tmp_path, fake):
    w = fake(mode="hide_after")                                                      # pencere ~0.9 sn sonra kendini gizler
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-Folder", str(tmp_path / FOLDER),
                        "-ProcessName", "python", "-SettleSec", "2.0", "-TimeoutSec", "10"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    skip_if_foreground_lock(r)
    assert r.returncode in (4, 6), r.stdout                                          # gizlenmis pencere: bulunamaz (4) veya odak degisti (6)
    assert w.enters() == 0                                                           # iki durumda da Enter gonderilmedi
