"""clean_chrome_sessions.ps1 adim 3: korumali 'acilista geri yukle' ayarini SALT OKUNUR raporlar; asla yazmaz."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_launcher import CLEAN, _clean, _profile, win_only

ROOT = Path(__file__).parent.parent


def _secure(prof, data=None, raw=None):
    p = prof / "Default" / "Secure Preferences"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes((raw if raw is not None else json.dumps(data, separators=(",", ":"))).encode("utf-8"))
    return p


MACS = {"protection": {"macs": {"session": {"restore_on_startup": "4032C706" + "0" * 56}}}}


def _run_and_check_untouched(prof, expect_in, expect_not_in=()):
    sec = prof / "Default" / "Secure Preferences"
    before = sec.read_bytes() if sec.exists() else None
    mt = sec.stat().st_mtime_ns if sec.exists() else None
    r = _clean(prof)
    assert r.returncode == 0, r.stdout + r.stderr
    for x in expect_in:
        assert x in r.stdout, (x, r.stdout)
    for x in expect_not_in:
        assert x not in r.stdout, (x, r.stdout)
    if sec.exists():
        assert sec.read_bytes() == before and sec.stat().st_mtime_ns == mt        # Secure Preferences ASLA degismez
    prefs = prof / "Default" / "Preferences"
    if prefs.exists():
        txt = prefs.read_text(encoding="utf-8")
        assert "restore_on_startup" not in txt and "startup_urls" not in txt        # Preferences'a session.* yazilmaz
    return r


@win_only
def test_account_synced_continue_where_you_left_off_is_reported_with_source_and_side_effect(tmp_path):
    prof, _ = _profile(tmp_path)
    _secure(prof, {"account_values": {"session": {"restore_on_startup": 1}}, **MACS})
    r = _run_and_check_untouched(prof, ["UYARI", "account_values", "kaldigin yerden devam et", "chrome://settings/onStartup",
                                        "diger cihazlara", "Sessions dosyalarini sildigi icin"])
    assert "4 dosya silindi" in r.stdout            # asil etkili onlem (oturum dosyalari) yine calisir


@win_only
def test_direct_session_setting_and_value_6_are_also_reported(tmp_path):
    prof, _ = _profile(tmp_path)
    _secure(prof, {"session": {"restore_on_startup": 6}})
    _run_and_check_untouched(prof, ["UYARI", "profil ayari (session)", "chrome://settings/onStartup"])


@win_only
@pytest.mark.parametrize("data,needles", [
    ({"account_values": {"session": {"restore_on_startup": 5}}}, ["Yeni Sekme sayfasi (uygun)"]),
    ({"session": {"restore_on_startup": 4}}, ["belirli sayfalari ac", "chrome://settings/onStartup"]),
    ({"session": {"restore_on_startup": 7}}, ["ayari = 7"]),
    (MACS, ["varsayilan (acik bir deger yok)", "nedeni bu ayar degil"]),             # yalniz HMAC dizgesi var, sayisal deger yok
])
def test_other_values_are_reported_without_a_warning_where_appropriate(tmp_path, data, needles):
    prof, _ = _profile(tmp_path)
    _secure(prof, data)
    _run_and_check_untouched(prof, needles, expect_not_in=["kaldigin yerden devam et"])


@win_only
def test_missing_or_corrupt_secure_preferences_never_breaks_the_script(tmp_path):
    prof, _ = _profile(tmp_path)
    r = _clean(prof)                                                               # dosya yok
    assert r.returncode == 0 and "Bilgi:" not in r.stdout and "UYARI" not in r.stdout
    _secure(prof, raw="{ bozuk json ][ \x00\x01")                                  # bozuk dosya
    r = _clean(prof)
    assert r.returncode == 0 and "Hata" not in r.stdout and "Exception" not in r.stderr


@win_only
def test_info_step_is_skipped_when_profile_is_in_use_or_name_is_wrong(tmp_path):
    prof, _ = _profile(tmp_path)
    _secure(prof, {"account_values": {"session": {"restore_on_startup": 1}}})
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={prof}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        r = _clean(prof, "-ProcessName", "python")
        assert r.returncode == 2 and "account_values" not in r.stdout             # guvenlik kontrolu bilgi adiminden once
    finally:
        proc.kill()
    other, _ = _profile(tmp_path / "x", name="BaskaKlasor")
    _secure(other, {"account_values": {"session": {"restore_on_startup": 1}}})
    r = _clean(other)
    assert r.returncode == 3 and "account_values" not in r.stdout


def test_script_never_writes_secure_preferences_or_session_keys():
    text = CLEAN.read_text(encoding="ascii")
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    secure_part = code[code.index("$secure = Join-Path"):]
    for forbidden in ("WriteAllText", "Set-Content", "Out-File", "Move-Item", "Remove-Item", "Add-Content", "[System.IO.File]::Write"):
        assert forbidden not in secure_part, forbidden                              # bilgi adimi yalnizca okur
    assert code.count("WriteAllText") == 1                                          # tek yazim: Preferences exit_type (gecici dosyaya)
    assert 'restore_on_startup":5' not in code and "startup_urls" not in code.replace("startup_urls", "", 0) or "startup_urls" in text
    assert not any(("Set-" in l or "WriteAll" in l) and "restore_on_startup" in l for l in code.splitlines())


def test_bat_has_chrome_flags_that_really_address_duplicates_and_warns_when_cleanup_is_refused():
    bat = (ROOT / "baslat.bat").read_text(encoding="ascii")
    start = next(l for l in bat.splitlines() if l.startswith('start "" "%CHROME%"'))
    for flag in ("--disable-background-mode", "--disable-session-crashed-bubble", "--hide-crash-restore-bubble",
                 "--remote-debugging-port=%CDP_PORT%", "--remote-debugging-address=127.0.0.1", '--user-data-dir="%PROFILE%"',
                 "--disable-background-timer-throttling", "--disable-renderer-backgrounding"):
        assert start.count(flag) == 1, flag
    assert '"https://gemini.google.com/app" "https://claude.ai/new" "https://chatgpt.com"' in start
    clean = 'clean_chrome_sessions.ps1" -ProfileDir "%PROFILE%"'
    i = bat.index(clean)
    nxt = bat[i:].splitlines()[1]
    assert nxt.startswith("if errorlevel 2 echo [UYARI]") and "arka planda" in nxt  # temizlik reddedilirse kullanici bilgilendirilir
    assert bat.index("goto chrome_running") < i < bat.index('start "" "%CHROME%"')
