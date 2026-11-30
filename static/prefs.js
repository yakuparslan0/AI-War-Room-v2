/* Görünüm tercihleri: gece/gündüz teması, görünüm ölçeği (%100/%115/%130) ve sürüklenebilir sütun ayırıcıları.
 * Hepsi localStorage'da kalıcı (erişilemezse sessizce varsayılana düşer).
 * Bu dosya <head> içinde ENGELLEYİCİ yüklenir: tema/ölçek ilk boyamadan önce uygulanır (satır içi betik CSP ile yasak).
 * Saf mantık (sanitizeTheme, sanitizeScale, clampCols) DOM'suzdur ve Node ile test edilir.
 */
"use strict";
(function (root) {
  const KEYS = { theme: "warroom.theme", scale: "warroom.scale", cols: "warroom.cols" };
  const THEMES = ["dark", "light"];
  const SCALES = [1, 1.15, 1.3];
  const LIMITS = { left: [220, 520], right: [280, 640], mid: 420, handle: 8 };
  const DEFAULTS = { left: 340, right: 430 };

  /* ---------------- saf mantık ---------------- */
  const sanitizeTheme = (v) => (THEMES.includes(v) ? v : "dark");
  const sanitizeScale = (v) => { const n = Number(v); return SCALES.find((s) => Math.abs(s - n) < 0.001) || 1; };
  const num = (x, d) => (x !== null && x !== "" && Number.isFinite(Number(x)) ? Number(x) : d);

  /** {left,right} (css px) -> sınırlar içinde; orta alan en az LIMITS.mid kalacak şekilde (önce sağ, sonra sol daralır). */
  function clampCols(cols, total) {
    const c = cols || {};
    let left = Math.min(Math.max(num(c.left, DEFAULTS.left), LIMITS.left[0]), LIMITS.left[1]);
    let right = Math.min(Math.max(num(c.right, DEFAULTS.right), LIMITS.right[0]), LIMITS.right[1]);
    const room = num(total, 0) - 2 * LIMITS.handle - LIMITS.mid;
    let over = left + right - room;
    if (over > 0) {
      const r = Math.min(over, right - LIMITS.right[0]); right -= r; over -= r;
      const l = Math.min(over, left - LIMITS.left[0]); left -= l;
    }
    return { left: Math.round(left), right: Math.round(right) };
  }

  const API = { KEYS, THEMES, SCALES, LIMITS, DEFAULTS, sanitizeTheme, sanitizeScale, clampCols };
  if (typeof module !== "undefined" && module.exports) module.exports = API;
  if (typeof document === "undefined") return;

  /* ---------------- depolama ---------------- */
  function read(key) { try { return root.localStorage.getItem(key); } catch (e) { return null; } }
  function write(key, val) { try { if (val === null) root.localStorage.removeItem(key); else root.localStorage.setItem(key, val); } catch (e) { /* özel mod vb. */ } }

  /* ---------------- tema + ölçek (ilk boyamadan önce) ---------------- */
  const html = document.documentElement;
  function applyTheme(t) {
    html.dataset.theme = t;
    const sw = document.getElementById("themeToggle");
    if (sw) {
      sw.setAttribute("aria-checked", String(t === "light"));
      const lab = sw.querySelector(".sw-label"); if (lab) lab.textContent = t === "light" ? "Gündüz" : "Gece";
    }
  }
  function applyScale(s) {
    if (s === 1) html.style.removeProperty("zoom"); else html.style.zoom = String(s);  // CSSOM: CSP style-src ile uyumlu
    const sel = document.getElementById("scaleSel"); if (sel) sel.value = String(s);
    reclamp();
  }
  let theme = sanitizeTheme(read(KEYS.theme));
  let scale = sanitizeScale(read(KEYS.scale));
  html.dataset.theme = theme;
  if (scale !== 1) html.style.zoom = String(scale);

  /* ---------------- sütun ayırıcıları ---------------- */
  let grid = null, leftCol = null, rightCol = null;
  let cols = null;  // kullanıcının seçtiği genişlikler (css px) veya null = duyarlı varsayılan

  function cssWidth(el) { return parseFloat(getComputedStyle(el).width) || el.offsetWidth; }
  function applyCols(c) {
    if (!grid) return;
    grid.style.setProperty("--col-left", c.left + "px");
    grid.style.setProperty("--col-right", c.right + "px");
    syncAria();
  }
  function current() { return { left: cssWidth(leftCol), right: cssWidth(rightCol) }; }
  function reclamp() {
    if (!grid || !cols) return;
    cols = clampCols(cols, cssWidth(grid));
    applyCols(cols);
  }
  function syncAria() {
    const l = document.getElementById("splitL"), r = document.getElementById("splitR");
    if (l) l.setAttribute("aria-valuenow", String(Math.round(cssWidth(leftCol))));
    if (r) r.setAttribute("aria-valuenow", String(Math.round(cssWidth(rightCol))));
  }
  function setWidth(which, desired) {
    const base = cols || current();
    const next = clampCols({ left: which === "left" ? desired : base.left, right: which === "right" ? desired : base.right }, cssWidth(grid));
    cols = next;
    applyCols(next);
  }
  function persistCols() { write(KEYS.cols, cols ? JSON.stringify(cols) : null); }
  function resetCols() { cols = null; grid.style.removeProperty("--col-left"); grid.style.removeProperty("--col-right"); persistCols(); syncAria(); }

  function startDrag(which, ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    const handle = ev.currentTarget, col = which === "left" ? leftCol : rightCol;
    // görsel px ↔ css px oranı (zoom'dan bağımsız): oran = ekranda ölçülen / hesaplanan genişlik
    const css0 = cssWidth(col), vis0 = col.getBoundingClientRect().width;
    const k = css0 > 0 && vis0 > 0 ? vis0 / css0 : 1;
    const x0 = ev.clientX;
    handle.setPointerCapture(ev.pointerId);
    handle.classList.add("dragging"); document.body.classList.add("resizing");
    const move = (e) => { const dx = (e.clientX - x0) / k; setWidth(which, css0 + (which === "left" ? dx : -dx)); };
    const up = () => {
      handle.classList.remove("dragging"); document.body.classList.remove("resizing");
      handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", up); handle.removeEventListener("pointercancel", up);
      persistCols();
    };
    handle.addEventListener("pointermove", move); handle.addEventListener("pointerup", up); handle.addEventListener("pointercancel", up);
    ev.preventDefault();
  }

  function wireSplitters() {
    grid = document.querySelector(".grid"); leftCol = document.querySelector(".col-left"); rightCol = document.querySelector(".col-right");
    if (!grid || !leftCol || !rightCol) return;
    for (const [id, which] of [["splitL", "left"], ["splitR", "right"]]) {
      const h = document.getElementById(id); if (!h) continue;
      h.addEventListener("pointerdown", (e) => startDrag(which, e));
      h.addEventListener("dblclick", resetCols);  // çift tık: varsayılana dön
      h.addEventListener("keydown", (e) => {
        const step = e.shiftKey ? 48 : 16;
        const dir = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (!dir) { if (e.key === "Home" || e.key === "Escape") { e.preventDefault(); resetCols(); } return; }
        e.preventDefault();
        setWidth(which, cssWidth(which === "left" ? leftCol : rightCol) + (which === "left" ? dir : -dir) * step);
        persistCols();
      });
    }
    try { const saved = JSON.parse(read(KEYS.cols) || "null"); if (saved && typeof saved === "object") { cols = clampCols(saved, cssWidth(grid)); applyCols(cols); } } catch (e) { cols = null; }
    syncAria();
    root.addEventListener("resize", () => { reclamp(); syncAria(); });
  }

  /* ---------------- denetimler ---------------- */
  function wireControls() {
    const sw = document.getElementById("themeToggle");
    if (sw) sw.addEventListener("click", () => { theme = theme === "light" ? "dark" : "light"; write(KEYS.theme, theme); applyTheme(theme); });
    const sel = document.getElementById("scaleSel");
    if (sel) sel.addEventListener("change", () => { scale = sanitizeScale(sel.value); write(KEYS.scale, String(scale)); applyScale(scale); });
    applyTheme(theme);
    if (sel) sel.value = String(scale);
  }

  function init() { wireControls(); wireSplitters(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();

  root.Prefs = Object.assign({ applyTheme, applyScale }, API);
})(typeof window !== "undefined" ? window : globalThis);
