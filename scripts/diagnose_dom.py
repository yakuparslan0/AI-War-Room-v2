"""SALT OKUNUR DOM tanilama: mesaj yazmaz, tiklamaz, gondermez.

Yaptiklari: CDP'ye baglanir, Gemini/Claude sekmelerini bulur, selectors.json'daki her seciciyi sayar,
ve eslesmeyenleri bulmaya yardim eden yalnizca OZNITELIK metadatasi (etiket, class, aria-label,
data-testid) toplar. Sohbet METNINI okumaz/yazdirmaz.

Kullanim:  .venv\\Scripts\\python.exe scripts\\diagnose_dom.py [--provider claude] [--out rapor.json]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.browser.browser_manager import BrowserManager, BrowserUnavailable  # noqa: E402
from app.browser.tab_discovery import candidates_for  # noqa: E402

SELECTOR_KEYS = ["input", "send_button", "stop_button", "loading", "user_message",
                 "assistant_message", "notice", "captcha"]

# Yalnizca metadata toplar; textContent/innerText ASLA okunmaz (aria-label/placeholder haric: arayuz etiketi).
COLLECT_JS = r"""
() => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const cls = e => (typeof e.className === 'string' ? e.className : '').split(/\s+/).filter(Boolean).slice(0, 6).join('.');
  const attrs = e => ({ tag: e.tagName.toLowerCase(), id: e.id || undefined, cls: cls(e) || undefined,
    role: e.getAttribute('role') || undefined, aria: (e.getAttribute('aria-label') || '').slice(0, 30) || undefined,
    testid: e.getAttribute('data-testid') || e.getAttribute('data-test-id') || undefined,
    placeholder: e.getAttribute('placeholder') || e.getAttribute('data-placeholder') || undefined,
    disabled: e.disabled || e.getAttribute('aria-disabled') === 'true' || undefined, visible: vis(e) });
  const editable = [...document.querySelectorAll('[contenteditable="true"], [contenteditable=""], textarea, [role="textbox"]')]
      .slice(0, 12).map(attrs);
  const buttons = [...document.querySelectorAll('button, [role="button"]')]
      .filter(b => b.getAttribute('aria-label') || b.getAttribute('data-testid') || b.getAttribute('data-test-id'))
      .slice(0, 80).map(attrs);
  const tagCounts = {};
  document.querySelectorAll('*').forEach(e => { const t = e.tagName.toLowerCase();
    if (t.includes('-') && /message|query|response|turn|chat|model|user|conversation|bubble/.test(t)) tagCounts[t] = (tagCounts[t] || 0) + 1; });
  const testids = {};
  document.querySelectorAll('[data-testid], [data-test-id]').forEach(e => {
    const v = e.getAttribute('data-testid') || e.getAttribute('data-test-id');
    if (/message|response|user|assistant|turn|stream|chat/i.test(v)) testids[v] = (testids[v] || 0) + 1; });
  const classes = {};
  document.querySelectorAll('[class]').forEach(e => { (typeof e.className === 'string' ? e.className : '').split(/\s+/).forEach(c => {
    if (/message|response|query|assistant|user-|stream|markdown|prose/i.test(c)) classes[c] = (classes[c] || 0) + 1; }); });
  const streaming = [...document.querySelectorAll('[data-is-streaming]')].map(e => e.getAttribute('data-is-streaming'));
  return { editable, buttons, tagCounts, testids, classes: Object.fromEntries(Object.entries(classes).slice(0, 40)), streaming };
}
"""


async def check_selectors(page, sel: dict) -> dict:
    out = {}
    for key in SELECTOR_KEYS:
        rows = []
        for s in sel.get(key, []):
            try:
                loc = page.locator(s)
                n = await loc.count()
                v = await loc.first.is_visible() if n else False
                rows.append({"selector": s, "count": n, "visible": v})
            except Exception as exc:  # gecersiz secici sozdizimi vb.
                rows.append({"selector": s, "error": str(exc)[:80]})
        out[key] = rows
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["gemini", "claude", "chatgpt"])
    ap.add_argument("--out")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    selectors = json.loads((ROOT / "config" / "selectors.json").read_text(encoding="utf-8"))
    mgr = BrowserManager(max_attempts=2, base_delay=0.5)
    try:
        tabs = await mgr.list_tabs()
    except BrowserUnavailable as exc:
        print(f"[HATA] {exc}")
        return 2

    print(f"Acik sekme sayisi: {len(tabs)}")
    for t in tabs:
        print(f"  - {t.url[:90]}")

    report: dict = {}
    for prov in ([args.provider] if args.provider else ["gemini", "claude", "chatgpt"]):
        cands = candidates_for(prov, tabs)
        print(f"\n===== {prov.upper()}: {len(cands)} sekme =====")
        if not cands:
            print("  sekme yok -> atlandi")
            continue
        if len(cands) > 1:
            print("  UYARI: birden fazla sekme; ilki incelenecek")
        page = cands[0].page
        res = await check_selectors(page, selectors[prov])
        meta = await page.evaluate(COLLECT_JS)
        report[prov] = {"url": cands[0].url, "selector_check": res, "discovered": meta}
        for key, rows in res.items():
            ok = [r for r in rows if r.get("count", 0) > 0]
            mark = "OK " if ok else "YOK"
            print(f"  [{mark}] {key:18s} " + ", ".join(f"{r['selector']}={r.get('count', 'ERR')}" for r in rows))
        print("  -- kesfedilen: editable --")
        for e in meta["editable"]:
            print("    ", {k: v for k, v in e.items() if v is not None})
        print("  -- kesfedilen: custom-element etiketleri --", meta["tagCounts"])
        print("  -- kesfedilen: data-testid --", meta["testids"])
        print("  -- kesfedilen: class adaylari --", meta["classes"])
        print("  -- data-is-streaming --", meta["streaming"])
        print("  -- kesfedilen: butonlar (aria/testid) --")
        for b in meta["buttons"]:
            print("    ", {k: v for k, v in b.items() if v is not None})

    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nRapor yazildi: {args.out}")
    await mgr.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
