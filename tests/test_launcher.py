"""baslat.bat ve scripts/free_port.ps1 (Windows)."""
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
BAT = (ROOT / "baslat.bat").read_text(encoding="utf-8")
PS1 = ROOT / "scripts" / "free_port.ps1"
win_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows'a ozgu")


def test_bat_is_ascii_only_and_has_no_bom():
    raw = (ROOT / "baslat.bat").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    raw.decode("ascii")  # cmd, UTF-8 Turkce karakterlerde satir ayrisimini bozabilir


def test_bat_chrome_flags_profile_and_start_urls():
    assert '--user-data-dir="%PROFILE%"' in BAT and 'set "PROFILE=%USERPROFILE%\AI_WarRoom_Chrome"' in BAT
    for flag in ("--remote-debugging-port=%CDP_PORT%", "--remote-debugging-address=127.0.0.1",
                 "--disable-background-timer-throttling", "--disable-renderer-backgrounding"):
        assert flag in BAT
    assert 'set "CDP_PORT=9222"' in BAT
    assert '"https://gemini.google.com/app" "https://claude.ai/new"' in BAT


def test_bat_server_command_waits_for_port_and_opens_edge():
    assert "uvicorn app.main:app --host 127.0.0.1 --port %PORT%" in BAT
    assert "0.0.0.0" not in BAT
    assert re.search(r'start "AI War Room Sunucu" /MIN cmd /k', BAT)
    assert ":waitloop" in BAT and "GEQ 30" in BAT and 'findstr /R /C:"127.0.0.1:%PORT% .*LISTENING"' in BAT
    assert 'start "" msedge "%URL%"' in BAT and 'set "URL=http://127.0.0.1:%PORT%"' in BAT
    # sira: port temizligi -> chrome -> sunucu -> bekleme -> edge
    idx = [BAT.index(x) for x in ("free_port.ps1", "--user-data-dir", "uvicorn app.main:app", ":waitloop", "msedge")]
    assert idx == sorted(idx)


def test_bat_does_not_duplicate_chrome_tabs_when_cdp_already_up():
    assert 'findstr /R /C:"127.0.0.1:%CDP_PORT% .*LISTENING"' in BAT and "goto chrome_running" in BAT


def test_app_main_exposes_asgi_app_for_uvicorn():
    from fastapi import FastAPI
    import app.main as m
    assert isinstance(m.app, FastAPI) and callable(m.create_app)


def _listener(code_suffix: str):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    code = (f"import socket,time;s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);"
            f"s.bind(('127.0.0.1',{port}));s.listen();time.sleep(120)")
    proc = subprocess.Popen([sys.executable, "-c", code, *code_suffix.split()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        with socket.socket() as c:
            if c.connect_ex(("127.0.0.1", port)) == 0:
                return proc, port
        time.sleep(0.1)
    proc.kill()
    raise RuntimeError("dinleyici acilmadi")


def _run_ps(port: int):
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1), "-Port", str(port)],
                          capture_output=True, text=True, timeout=60)


@win_only
def test_free_port_noop_when_port_is_free():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = _run_ps(port)
    assert r.returncode == 0 and "serbest" in r.stdout


@win_only
def test_free_port_kills_stale_uvicorn_process():
    proc, port = _listener("uvicorn")  # komut satirinda 'uvicorn' gecen python sureci
    try:
        r = _run_ps(port)
        assert r.returncode == 0, r.stdout
        assert "kapatildi" in r.stdout
        proc.wait(timeout=10)
        assert proc.poll() is not None
    finally:
        proc.kill()


@win_only
def test_free_port_refuses_to_kill_unrelated_process():
    proc, port = _listener("baska-uygulama")
    try:
        r = _run_ps(port)
        assert r.returncode == 2 and "UYARI" in r.stdout
        assert proc.poll() is None  # surece dokunulmadi
    finally:
        proc.kill()


# ---------------------------------------------------------------- Chrome oturum temizligi
CLEAN = ROOT / "scripts" / "clean_chrome_sessions.ps1"


def test_clean_script_and_bat_are_ascii_only():
    CLEAN.read_bytes().decode("ascii")  # PowerShell 5.1, BOM'suz UTF-8'i yanlis okur
    (ROOT / "baslat.bat").read_bytes().decode("ascii")


def test_bat_cleans_sessions_only_in_the_branch_that_launches_chrome_and_before_it():
    bat = (ROOT / "baslat.bat").read_text(encoding="utf-8")
    call = 'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\clean_chrome_sessions.ps1" -ProfileDir "%PROFILE%"'
    assert bat.count(call) == 1
    idx = [bat.index(x) for x in ("goto chrome_running", call, 'start "" "%CHROME%"', ":chrome_running")]
    assert idx == sorted(idx)  # CDP acikken (chrome_running dali) temizlik atlanir; temizlik Chrome'dan once


def _profile(tmp_path, name="AI_WarRoom_Chrome"):
    prof = tmp_path / name
    sess = prof / "Default" / "Sessions"
    sess.mkdir(parents=True)
    for n in ("Session_13440277618795272", "Session_13440278287755415", "Tabs_13440277618978239", "Tabs_13440278287937155"):
        (sess / n).write_text("eski oturum")
    (sess / "BASKA_DOSYA.txt").write_text("dokunma")        # Chrome'un oturum adi kalibina uymaz
    (sess / "Session_abc").write_text("dokunma")            # sayi degil
    (sess / "alt").mkdir(); (sess / "alt" / "Session_1").write_text("dokunma")  # alt klasor
    (prof / "Default" / "Preferences").write_text("{}")
    (prof / "Default" / "Cookies").write_text("giris bilgisi")
    return prof, sess


def _clean(profile, *extra):
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(CLEAN), "-ProfileDir", str(profile), *extra],
                          capture_output=True, text=True, timeout=60)


@win_only
def test_clean_removes_only_chrome_session_files_and_keeps_logins(tmp_path):
    prof, sess = _profile(tmp_path)
    r = _clean(prof)
    assert r.returncode == 0 and "4 dosya silindi" in r.stdout, r.stdout + r.stderr
    left = sorted(p.name for p in sess.iterdir())
    assert left == ["BASKA_DOSYA.txt", "Session_abc", "alt"]                     # yalniz Session_<sayi> / Tabs_<sayi> silindi
    assert (sess / "alt" / "Session_1").exists()
    assert (prof / "Default" / "Cookies").read_text() == "giris bilgisi" and (prof / "Default" / "Preferences").exists()
    assert _clean(prof).returncode == 0                                            # ikinci calistirma: idempotent


@win_only
def test_clean_with_no_sessions_folder_is_a_noop(tmp_path):
    prof = tmp_path / "AI_WarRoom_Chrome"
    prof.mkdir()
    r = _clean(prof)
    assert r.returncode == 0 and "temizlenecek bir sey yok" in r.stdout


@win_only
def test_clean_refuses_unexpected_profile_folder_name(tmp_path):
    prof, sess = _profile(tmp_path, name="BaskaKlasor")
    r = _clean(prof)
    assert r.returncode == 3 and "Beklenmeyen profil klasoru" in r.stdout
    assert (sess / "Session_13440277618795272").exists()                           # hicbir sey silinmedi


@win_only
def test_clean_refuses_when_a_process_uses_the_profile(tmp_path):
    prof, sess = _profile(tmp_path)
    # komut satirinda profil yolu gecen calisan bir surec (gercek Chrome yerine python; -ProcessName ile eslestirilir)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={prof}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        r = _clean(prof, "-ProcessName", "python")
        assert r.returncode == 2 and "acik bir Chrome" in r.stdout, r.stdout
        assert (sess / "Session_13440277618795272").exists() and (sess / "Tabs_13440278287937155").exists()  # silinmedi
    finally:
        proc.kill()
    assert _clean(prof, "-ProcessName", "python").returncode == 0                  # surec kapaninca temizler


@win_only
def test_clean_does_not_follow_a_junction(tmp_path):
    prof = tmp_path / "AI_WarRoom_Chrome"
    (prof / "Default").mkdir(parents=True)
    victim = tmp_path / "baska_yer"
    victim.mkdir()
    (victim / "Session_1").write_text("kurban dosya")
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(prof / "Default" / "Sessions"), str(victim)], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("junction olusturulamadi")
    out = _clean(prof)
    assert out.returncode == 3 and "baglanti" in out.stdout
    assert (victim / "Session_1").read_text() == "kurban dosya"                    # hedefe dokunulmadi
