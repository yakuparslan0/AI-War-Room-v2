"""clean_chrome_sessions.ps1: Preferences icinde exit_type Crashed -> Normal (ayni guvenlik kontrolleriyle)."""
import json
import subprocess
import sys
import time

import pytest

from tests.test_launcher import CLEAN, _clean, _profile, win_only

PREFS = {"profile": {"exit_type": "Crashed", "name": "Kişi 1: ğüşiöç ĞÜŞİÖÇ", "avatar_index": 26},
         "session": {"restore_on_startup": 1, "startup_urls": ["https://claude.ai/new"]},
         "baska": {"not": "Crashed", "exit_type_note": "Crashed"},
         "list": [1, 2, {"k": "v"}]}


def _write_prefs(prof, text=None):
    p = prof / "Default" / "Preferences"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = text if text is not None else json.dumps(PREFS, ensure_ascii=False, separators=(",", ":"))
    p.write_bytes(body.encode("utf-8"))
    return p


@win_only
def test_prefs_crashed_becomes_normal_preserving_everything_else(tmp_path):
    prof, sess = _profile(tmp_path)
    p = _write_prefs(prof)
    r = _clean(prof)
    assert r.returncode == 0 and "Crashed -> Normal duzeltildi" in r.stdout and "4 dosya silindi" in r.stdout, r.stdout
    raw = p.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")                                  # BOM yok: Chrome JSON'u BOM ile okuyamaz
    data = json.loads(raw.decode("utf-8"))
    expected = json.loads(json.dumps(PREFS))
    expected["profile"]["exit_type"] = "Normal"
    assert data == expected                                                    # baska HICBIR alan degismedi (Turkce karakterler dahil)
    assert data["baska"] == {"not": "Crashed", "exit_type_note": "Crashed"}    # baska alanlardaki 'Crashed' metni dokunulmadi
    assert not list((prof / "Default").glob("*.tmp"))                          # gecici dosya kalmadi


@win_only
def test_prefs_spaced_json_variant_is_handled(tmp_path):
    prof, _ = _profile(tmp_path)
    p = _write_prefs(prof, '{\n  "profile": {\n    "exit_type" : "Crashed",\n    "x": 1\n  }\n}')
    assert _clean(prof).returncode == 0
    assert json.loads(p.read_text(encoding="utf-8")) == {"profile": {"exit_type": "Normal", "x": 1}}


@win_only
def test_prefs_already_normal_is_left_byte_identical(tmp_path):
    prof, _ = _profile(tmp_path)
    p = _write_prefs(prof, '{"profile":{"exit_type":"Normal","name":"ğ"}}')
    before, mt = p.read_bytes(), p.stat().st_mtime_ns
    r = _clean(prof)
    assert r.returncode == 0 and "zaten Normal" in r.stdout
    assert p.read_bytes() == before and p.stat().st_mtime_ns == mt              # dosya hic yeniden yazilmadi


@win_only
def test_prefs_fixed_even_when_sessions_folder_is_missing_and_missing_prefs_is_ok(tmp_path):
    prof = tmp_path / "AI_WarRoom_Chrome"
    prof.mkdir()
    assert _clean(prof).returncode == 0                                        # ne Sessions ne Preferences
    p = _write_prefs(prof)                                                     # yalniz Preferences (Sessions yok)
    r = _clean(prof)
    assert r.returncode == 0 and "temizlenecek bir sey yok" in r.stdout and "Crashed -> Normal" in r.stdout
    assert json.loads(p.read_text(encoding="utf-8"))["profile"]["exit_type"] == "Normal"


@win_only
def test_prefs_untouched_when_profile_is_in_use(tmp_path):
    prof, sess = _profile(tmp_path)
    p = _write_prefs(prof)
    before = p.read_bytes()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"--user-data-dir={prof}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        r = _clean(prof, "-ProcessName", "python")
        assert r.returncode == 2 and "acik bir Chrome" in r.stdout
        assert p.read_bytes() == before                                        # Preferences degismedi
        assert (sess / "Session_13440277618795272").exists()                   # oturum dosyalari da silinmedi
    finally:
        proc.kill()
    assert _clean(prof, "-ProcessName", "python").returncode == 0              # surec kapaninca duzeltir
    assert json.loads(p.read_text(encoding="utf-8"))["profile"]["exit_type"] == "Normal"


@win_only
def test_prefs_untouched_when_profile_folder_name_is_wrong(tmp_path):
    other, _ = _profile(tmp_path, name="BaskaKlasor")
    p = _write_prefs(other)
    before = p.read_bytes()
    r = _clean(other)
    assert r.returncode == 3 and p.read_bytes() == before


@win_only
def test_prefs_untouched_when_sessions_is_a_junction(tmp_path):
    prof = tmp_path / "AI_WarRoom_Chrome"
    (prof / "Default").mkdir(parents=True)
    victim = tmp_path / "hedef"
    victim.mkdir()
    (victim / "Session_1").write_text("kurban")
    mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(prof / "Default" / "Sessions"), str(victim)], capture_output=True)
    if mk.returncode != 0:
        pytest.skip("junction olusturulamadi")
    p = _write_prefs(prof)
    before = p.read_bytes()
    r = _clean(prof)
    assert r.returncode == 3 and p.read_bytes() == before                      # guvenlik reddinde hicbir sey degismez
    assert (victim / "Session_1").read_text() == "kurban"


def test_script_documents_both_steps_and_is_safe_by_construction():
    text = CLEAN.read_text(encoding="ascii")
    assert '"exit_type"\\s*:\\s*"Crashed"' in text and '"exit_type":"Normal"' in text
    assert "UTF8Encoding($false)" in text and "Move-Item" in text                # BOM'suz + atomik yazim
    # guvenlik kontrolleri (klasor adi, calisan Chrome) iki adimdan ONCE gelir
    assert text.index("AI_WarRoom_Chrome') {") < text.index("$running") < text.index("# --- 1) eski oturum") < text.index("# --- 2) Preferences")
