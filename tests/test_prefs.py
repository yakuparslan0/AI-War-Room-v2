"""Son cila: gece/gunduz temasi, gorunum olcegi, surukleyilebilir sutun ayiricilari (prefs.js)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "static"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node yok")
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
JS = (STATIC / "prefs.js").read_text(encoding="utf-8")


def node(body, data=None):
    code = ("const P=require(process.env.PREFS);const D=JSON.parse(require('fs').readFileSync(0,'utf8'));"
            f"console.log(JSON.stringify((function(){{{body}}})()));")
    import os
    r = subprocess.run([NODE, "-e", code], input=json.dumps(data if data is not None else {}), capture_output=True, text=True,
                       encoding="utf-8", timeout=30, env={**os.environ, "PREFS": str(STATIC / "prefs.js")})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ---------------------------------------------------------------- saf mantik (Node)
@needs_node
def test_sanitize_theme_and_scale_reject_garbage():
    out = node("return {t: D.t.map(P.sanitizeTheme), s: D.s.map(P.sanitizeScale)};",
               {"t": ["light", "dark", "LIGHT", "", None, "mor", 5], "s": ["1", "1.15", 1.3, "1.30", "2", "abc", None, 0, "1.2"]})
    assert out["t"] == ["light", "dark", "dark", "dark", "dark", "dark", "dark"]
    assert out["s"] == [1, 1.15, 1.3, 1.3, 1, 1, 1, 1, 1]  # yalniz %100/%115/%130; bozuk deger -> %100


@needs_node
def test_clamp_cols_enforces_limits_and_keeps_middle_area():
    out = node("return D.map(([c, t]) => P.clampCols(c, t));", [
        [{"left": 340, "right": 430}, 1920],           # sığıyor: aynen
        [{"left": 10, "right": 9999}, 1920],            # sınırlara kırpılır
        [{"left": 520, "right": 640}, 1200],            # orta >= 420 için önce sağ, sonra sol daralır
        [{"left": "x", "right": None}, 1920],           # bozuk -> varsayılan
        [{"left": 340, "right": 430}, 600],             # çok dar pencere: alt sınırlar korunur
        [None, 1920],
    ])
    assert out[0] == {"left": 340, "right": 430}
    assert out[1] == {"left": 220, "right": 640}
    L, R = out[2]["left"], out[2]["right"]
    assert L >= 220 and R >= 280 and 1200 - L - R - 16 >= 420 - 1       # orta alan korunur (yuvarlama payı)
    assert out[3] == {"left": 340, "right": 430} and out[5] == {"left": 340, "right": 430}
    assert out[4] == {"left": 220, "right": 280}


@needs_node
def test_clamp_cols_shrinks_right_before_left():
    out = node("return P.clampCols({left: 400, right: 500}, 1100);")
    # oda = 1100 - 16 - 420 = 664; 900 > 664 -> 236 fazla: sağdan (500->280: 220 alır), kalan 16 soldan
    assert out == {"left": 384, "right": 280}


def test_prefs_logic_is_dom_free_and_storage_is_guarded():
    code = re.sub(r"/\*.*?\*/", "", JS, flags=re.S)
    assert "try { return root.localStorage.getItem" in code and "catch" in code  # erisilemezse varsayilana duser
    assert not re.search(r"\.(innerHTML|outerHTML)\b|insertAdjacentHTML|\beval\(|new Function|setAttribute\(\s*[\"']style", code)
    assert "http://" not in code and "https://" not in code
    for key in ('"warroom.theme"', '"warroom.scale"', '"warroom.cols"'):
        assert key in code


@needs_node
def test_prefs_js_syntax():
    assert subprocess.run([NODE, "--check", str(STATIC / "prefs.js")], capture_output=True).returncode == 0


# ---------------------------------------------------------------- HTML yapisi
def test_html_has_theme_switch_scale_select_and_splitters():
    assert HTML.index("/static/prefs.js") < HTML.index("</head>")  # ilk boyamadan once (engelleyici)
    assert 'id="themeToggle"' in HTML and 'role="switch"' in HTML and "Gece / Gündüz" in HTML
    assert 'id="scaleSel"' in HTML
    assert [m for m in re.findall(r'<option value="([\d.]+)">%(\d+)</option>', HTML)] == [("1", "100"), ("1.15", "115"), ("1.3", "130")]
    for sid in ("splitL", "splitR"):
        m = re.search(rf'<div class="splitter" id="{sid}"[^>]*>', HTML)
        assert m and 'role="separator"' in m.group(0) and 'aria-orientation="vertical"' in m.group(0) and 'tabindex="0"' in m.group(0)
    # sira: sol sutun, ayirici, orta, ayirici, sag
    order = [HTML.index(x) for x in ('class="col col-left"', 'id="splitL"', 'class="col col-mid"', 'id="splitR"', 'class="col col-right"')]
    assert order == sorted(order)
    assert " style=" not in HTML and "<script>" not in HTML  # CSP: satir ici stil/betik yok


# ---------------------------------------------------------------- CSS: tema + duzen
def rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def lum(c):
    f = lambda v: (v / 255 / 12.92) if v / 255 <= 0.03928 else (((v / 255) + 0.055) / 1.055) ** 2.4
    r, g, b = (f(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((lum(rgb(a)), lum(rgb(b))), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def theme_vars(selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert m, selector
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", m.group(1)))


@pytest.mark.parametrize("selector", [":root {", ':root[data-theme="light"] {'])
def test_theme_text_colors_meet_wcag_aa_on_every_surface(selector):
    v = theme_vars(selector.rstrip(" {"))
    surfaces = [v["bg"], v["bg-2"], v["bg-3"]]
    for name in ("text", "muted", "dim", "accent", "ok", "warn", "err", "risk", "gemini", "claude", "user"):
        if name not in v:
            continue
        for s in surfaces:
            assert contrast(v[name], s) >= 4.5, f"{selector} --{name} {v[name]} on {s}: {contrast(v[name], s):.2f}"


def test_light_theme_defines_required_variables_and_aliases():
    light = theme_vars(':root[data-theme="light"]')
    for name in ("bg", "bg-2", "text", "line", "line-2", "muted", "accent", "ok", "warn", "err"):
        assert name in light
    assert "--surface: var(--bg-2)" in CSS and "--border: var(--line)" in CSS  # --surface / --border takma adlari
    assert light["bg"] != theme_vars(":root")["bg"] and lum(rgb(light["bg"])) > 0.8 and lum(rgb(light["text"])) < 0.05
    assert "color-scheme: light" in CSS and "color-scheme: dark" in CSS


def test_light_theme_overrides_dark_hardcoded_surfaces():
    for sel in (".floor-plate", ".station .pad", ".bubble rect", ".inline-code", ".btn.primary", ".meet-bubble.final", ".impl-info"):
        assert re.search(r':root\[data-theme="light"\] ' + re.escape(sel) + r"[ ,{]", CSS), sel


def test_layout_uses_variables_splitters_and_container_queries():
    assert "--col-left: 340px; --col-right: 430px;" in CSS
    assert ".splitter" in CSS and "cursor: col-resize" in CSS and "touch-action: none" in CSS and "body.resizing" in CSS
    assert re.search(r"\.view \{[^}]*container: view / size", CSS)
    assert "@container view (min-width: 1020px)" in CSS and "100cqh" in CSS
    assert "vh -" not in re.search(r"/\* Canlı Stüdyo: \.view.*?\.station\.s-disabled", CSS, re.S).group(0)  # studyoda vh yok: zoom'dan bagimsiz
    assert "@media (max-width: 900px) { body { height: auto; } .grid { display: block; } .splitter { display: none; }" in CSS
    assert "@media (max-width: 1600px) { .grid { --col-left: 300px; --col-right: 380px; } }" in CSS


def test_avatars_disambiguate_chatgpt_from_claude():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert re.search(r'AVATAR_TEXT = \{ gemini: "G", claude: "C", chatgpt: "GPT" \}', js)
    assert ".avatar.chatgpt { font-size: 13px" in CSS
