/* Canlı Stüdyo: izometrik ajan çalışma sahnesi.
 * Bölüm 1: saf mantık (derive / stats / bubbleText): DOM'suz, Node ile test edilir.
 * Bölüm 2: SVG sahne: yalnızca DOM API ile kurulur (innerHTML / satır içi stil yok; CSP uyumlu), harici kaynak yok.
 */
"use strict";
(function (root) {
  const ACTIVE = new Set(["queued", "sending", "generating"]);
  const BAD = new Set(["failed", "interrupted", "cancelled", "completion_uncertain", "send_uncertain"]);
  const LIVE = new Set(["running", "paused", "waiting_for_user"]);
  const AGENTS = ["gemini", "claude", "chatgpt"];
  const NAME = { user: "Kontrol Masası", gemini: "Gemini İstasyonu", claude: "Claude İstasyonu", chatgpt: "ChatGPT İstasyonu", console: "Ortak Karar Konsolu" };
  const SHORT = { user: "Kontrol Masası", gemini: "Gemini", claude: "Claude", chatgpt: "ChatGPT", console: "Karar Konsolu" };
  const LABEL = { idle: "Hazır", thinking: "Düşünüyor", answering: "Yanıtlıyor", transferring: "Aktarılıyor", done: "Tamamlandı", error: "Hata", preparing: "Hazırlanıyor", disabled: "Devre Dışı" };

  /* ------------------------- 1) saf mantık ------------------------- */
  function parseTime(s) { const t = Date.parse(s || ""); return Number.isFinite(t) ? t : null; }
  function fmtSec(ms) { return (ms / 1000).toFixed(1) + " sn"; }

  function derive(messages, run, now, activeSet) {
    const withRun = messages.filter((m) => m.run_id);
    const runId = run && run.id ? run.id : (withRun.length ? withRun[withRun.length - 1].run_id : null);
    const live = !!run && LIVE.has(run.status);
    const msgs = messages.filter((m) => m.run_id === runId && AGENTS.includes(m.sender_type));
    const st = {};
    const lastOf = {};
    for (const p of AGENTS) {
      const own = msgs.filter((m) => m.sender_type === p);
      const m = own.length ? own[own.length - 1] : null;
      lastOf[p] = m;
      const o = { status: "idle", since: null, ms: null, chars: 0, final: false, error: null, target: null };
      if (m) {
        o.chars = (m.raw_content || "").length;
        o.final = m.kind === "final_decision";
        if (ACTIVE.has(m.status)) {
          o.status = m.status === "generating" && o.chars > 0 ? "answering" : "thinking";
          o.since = parseTime(m.created_at);
        } else if (m.status === "completed") { o.status = "done"; o.ms = m.latency_ms || null; }
        else if (BAD.has(m.status)) { o.status = "error"; o.error = m.error_detail || m.status; }
      }
      if (activeSet && !activeSet.has(p)) { o.status = "disabled"; o.since = null; o.error = null; o.ms = null; }  // kadro dışı
      st[p] = o;
    }

    // aktarım: bağlam, aktif ajanın istemine ulaşırken (düşünüyor) veya ortak karar akarken (konsola)
    let transfer = null;
    const active = AGENTS.find((p) => st[p].status === "thinking" || st[p].status === "answering");
    if (active) {
      const cur = lastOf[active];
      if (st[active].status === "thinking") {
        const idx = msgs.indexOf(cur);
        const prev = msgs.slice(0, idx).reverse().find((m) => m.status === "completed" && m.sender_type !== active);
        transfer = { from: prev ? prev.sender_type : "user", to: active, reason: st[active].final ? "synthesis" : "context" };
      } else if (st[active].final) {
        transfer = { from: active, to: "console", reason: "result" };
      }
    }

    const fin = [...messages].reverse().find((m) => m.run_id === runId && m.kind === "final_decision");
    const con = { status: "idle", since: null, ms: null, chars: 0, error: null, target: null };
    if (fin) {
      con.chars = (fin.raw_content || "").length;
      if (ACTIVE.has(fin.status)) { con.status = "preparing"; con.since = parseTime(fin.created_at); }
      else if (fin.status === "completed") { con.status = "done"; con.ms = fin.latency_ms || null; }
      else if (BAD.has(fin.status)) { con.status = "error"; con.error = fin.error_detail || fin.status; }
    }
    const usr = { status: msgs.length ? "done" : "idle", since: null, ms: null, chars: 0, error: null, target: null };

    // kaynak istasyon "aktarılıyor" durumuna geçer (yalnızca boşta/tamamlanmışsa)
    if (transfer && transfer.from !== transfer.to) {
      const src = transfer.from === "user" ? usr : st[transfer.from];
      if (src && (src.status === "idle" || src.status === "done")) { src.status = "transferring"; src.target = transfer.to; }
    }
    return { runId, live, transfer, stations: { user: usr, gemini: st.gemini, claude: st.claude, chatgpt: st.chatgpt, console: con }, now };
  }

  function bubbleText(key, s, now) {
    const el = s.since ? Math.max(0, now - s.since) : null;
    switch (s.status) {
      case "thinking": return { title: "Düşünüyor…", detail: el != null ? fmtSec(el) : "" };
      case "answering": return { title: "Yanıtlıyor…", detail: (el != null ? fmtSec(el) + " · " : "") + s.chars + " krk" };
      case "preparing": return { title: "Ortak karar hazırlanıyor…", detail: (el != null ? fmtSec(el) + " · " : "") + s.chars + " krk" };
      case "transferring": return { title: "Aktarılıyor…", detail: s.target ? "→ " + SHORT[s.target] : "" };
      case "done": if (key === "user") return { title: "Görev iletildi ✓", detail: "" };
        return { title: "Tamamlandı ✓", detail: (s.ms ? fmtSec(s.ms) + " · " : "") + s.chars + " krk" };
      case "error": return { title: "Hata ⚠", detail: String(s.error || "").slice(0, 34) };
      case "disabled": return { title: "Devre Dışı", detail: "Turlara katılmıyor" };
      default: return { title: key === "user" ? "Görev bekleniyor" : "Hazır", detail: "" };
    }
  }

  function stats(messages, key) {
    if (key === "user") {
      const own = messages.filter((m) => m.sender_type === "user");
      return { count: own.length, interjects: own.filter((m) => m.round_number > 0).length };
    }
    const own = key === "console" ? messages.filter((m) => m.kind === "final_decision") : messages.filter((m) => m.sender_type === key);
    const done = own.filter((m) => m.status === "completed");
    const lat = done.map((m) => m.latency_ms).filter(Boolean);
    return {
      count: own.length, completed: done.length, errors: own.filter((m) => BAD.has(m.status)).length,
      avgMs: lat.length ? lat.reduce((a, b) => a + b, 0) / lat.length : null,
      lastMs: lat.length ? lat[lat.length - 1] : null,
      chars: done.reduce((a, m) => a + (m.raw_content || "").length, 0),
    };
  }

  function lastSummary(messages, key) {
    const clip = (t) => { t = (t || "").trim(); return t.length > 520 ? t.slice(0, 520).trimEnd() + "…" : t; };
    if (key === "user") {
      const u = messages.filter((m) => m.sender_type === "user");
      return u.length ? { text: clip(u[0].raw_content), meta: "İlk görev" } : null;
    }
    const pool = key === "console" ? messages.filter((m) => m.kind === "final_decision") : messages.filter((m) => m.sender_type === key);
    const ok = pool.filter((m) => m.status === "completed" && (m.raw_content || "").trim());
    const m = ok[ok.length - 1];
    return m ? { text: clip(m.summary_content || m.raw_content), meta: (m.kind === "final_decision" ? "Ortak karar" : "Tur " + m.round_number) } : null;
  }

  const API = { derive, bubbleText, stats, lastSummary, fmtSec, LABEL, NAME };
  if (typeof module !== "undefined" && module.exports) module.exports = API;
  if (typeof document === "undefined") return;

  /* ------------------------- 2) SVG sahne ------------------------- */
  const SVGNS = "http://www.w3.org/2000/svg";
  const reduceMotion = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const ANCHOR = { user: { x: 152, y: 560 }, gemini: { x: 175, y: 215 }, claude: { x: 500, y: 215 }, chatgpt: { x: 825, y: 215 }, console: { x: 640, y: 575 } };
  const PAIRS = [["user", "gemini"], ["user", "claude"], ["user", "chatgpt"], ["gemini", "claude"], ["claude", "chatgpt"],
    ["gemini", "chatgpt"], ["gemini", "console"], ["claude", "console"], ["chatgpt", "console"]];
  // Bağlantı geometrisi: ikinci dereceden Bézier. Aynı sıradaki uzak iki ajan (Gemini–ChatGPT) Claude'un altından yay çizer.
  function geom(a, b) {
    const A = ANCHOR[a], B = ANCHOR[b];
    const p0 = [A.x, A.y + 40], p1 = [B.x, B.y + 40];
    let c = [(p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2];
    if (AGENTS.includes(a) && AGENTS.includes(b) && Math.abs(A.x - B.x) > 400) c = [c[0], c[1] + 260];
    return { p0, c, p1 };
  }
  const bez = (g, t) => [0, 1].map((i) => (1 - t) * (1 - t) * g.p0[i] + 2 * (1 - t) * t * g.c[i] + t * t * g.p1[i]);

  function svg(tag, attrs) {
    const n = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    return n;
  }
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v);
    }
    for (const kid of kids.flat()) if (kid != null) n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return n;
  }
  const iso = (x, y, z) => [(x - y) * 0.866, (x + y) * 0.5 - z];
  const pts = (list) => list.map(([x, y, z]) => iso(x, y, z).map((n) => n.toFixed(1)).join(",")).join(" ");

  function box(parent, gx, gy, z0, w, d, h, cls) {
    const x0 = gx - w / 2, x1 = gx + w / 2, y0 = gy - d / 2, y1 = gy + d / 2, z1 = z0 + h;
    const g = svg("g", { class: "box " + cls });
    g.append(svg("polygon", { class: "face-left", points: pts([[x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1]]) }));
    g.append(svg("polygon", { class: "face-right", points: pts([[x1, y1, z0], [x1, y0, z0], [x1, y0, z1], [x1, y1, z1]]) }));
    g.append(svg("polygon", { class: "face-top", points: pts([[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]) }));
    parent.append(g);
    return g;
  }

  function buildStation(key) {
    const a = ANCHOR[key];
    const g = svg("g", { class: `station ${key} s-idle`, transform: `translate(${a.x},${a.y})`, tabindex: "0", role: "button", "aria-label": NAME[key], "data-key": key });
    g.append(svg("ellipse", { class: "ring", cx: 0, cy: 36, rx: 138, ry: 74 }));
    g.append(svg("ellipse", { class: "pad", cx: 0, cy: 36, rx: 124, ry: 66 }));
    if (key === "console") {
      box(g, 0, 0, 0, 176, 112, 16, "base");
      box(g, 0, -34, 16, 128, 6, 78, "monitor");
      g.append(svg("polygon", { class: "screen", points: pts([[-60, -31, 22], [60, -31, 22], [60, -31, 88], [-60, -31, 88]]) }));
      const [hx, hy] = iso(0, 14, 16);
      g.append(svg("ellipse", { class: "holo", cx: hx, cy: hy, rx: 46, ry: 22 }));
    } else {
      box(g, 0, 0, 0, 142, 86, 30, "desk");
      box(g, 0, -24, 30, 78, 6, 48, "monitor");
      g.append(svg("polygon", { class: "screen", points: pts([[-35, -21, 35], [35, -21, 35], [35, -21, 73], [-35, -21, 73]]) }));
      if (key === "user") box(g, 0, 16, 30, 54, 20, 3, "keyboard");
      box(g, 0, 50, 0, 26, 26, 34, "avatar-body");
      const [cx, cy] = iso(0, 50, 50);
      g.append(svg("circle", { class: "avatar-head", cx, cy, r: 14 }));
      g.append(svg("circle", { class: "avatar-eye", cx: cx - 4.5, cy: cy - 1, r: 2 }));
      g.append(svg("circle", { class: "avatar-eye", cx: cx + 4.5, cy: cy - 1, r: 2 }));
    }
    const label = svg("text", { class: "label", x: 0, y: 132, "text-anchor": "middle" });
    label.textContent = NAME[key];
    g.append(label);
    const by = key === "console" ? -138 : -128;
    const bubble = svg("g", { class: "bubble", transform: `translate(0,${by})` });
    bubble.append(svg("rect", { x: -128, y: -34, width: 256, height: 64, rx: 12 }));
    bubble.append(svg("polygon", { class: "tail", points: "-10,30 10,30 0,42" }));
    const t1 = svg("text", { class: "b-title", x: 0, y: -8, "text-anchor": "middle" });
    const t2 = svg("text", { class: "b-detail", x: 0, y: 18, "text-anchor": "middle" });
    bubble.append(t1, t2);
    g.append(bubble);
    return { g, t1, t2, cls: "s-idle" };
  }

  let rootEl = null, nodes = {}, links = {}, packets = [], cardEl = null, hintEl = null;
  let input = null, view = null, selected = null, userPicked = false;
  let raf = 0, timer = 0, running = false, lastSlow = 0;

  function buildScene() {
    const s = svg("svg", { class: "studio-svg", viewBox: "0 40 1000 690", role: "img", "aria-label": "Canlı Stüdyo: ajan çalışma sahnesi" });
    const floor = svg("g", { class: "floor" });
    // eşkenar dörtgen zemin: L köşesinden iki kenar vektörüyle (a,b) ∈ [0,1]² parametrik ızgara
    const L = [-40, 390], T = [500, 55], B = [500, 725];
    const P = (u, v) => [L[0] + u * (T[0] - L[0]) + v * (B[0] - L[0]), L[1] + u * (T[1] - L[1]) + v * (B[1] - L[1])];
    floor.append(svg("polygon", { class: "floor-plate", points: [P(0, 0), P(1, 0), P(1, 1), P(0, 1)].map((p) => p.join(",")).join(" ") }));
    for (let i = 1; i < 10; i++) {
      const f = i / 10;
      const [x1, y1] = P(f, 0), [x2, y2] = P(f, 1), [x3, y3] = P(0, f), [x4, y4] = P(1, f);
      floor.append(svg("line", { class: "floor-line", x1, y1, x2, y2 }), svg("line", { class: "floor-line", x1: x3, y1: y3, x2: x4, y2: y4 }));
    }
    s.append(floor);
    const linkLayer = svg("g", { class: "links" });
    for (const [a, b] of PAIRS) {
      const g = geom(a, b);
      const l = svg("path", { class: "link", d: `M${g.p0[0]},${g.p0[1]} Q${g.c[0]},${g.c[1]} ${g.p1[0]},${g.p1[1]}` });
      linkLayer.append(l);
      links[a + ">" + b] = l;
    }
    s.append(linkLayer);
    // arkadan öne çizim (y'ye göre) → doğru örtüşme
    for (const key of Object.keys(ANCHOR).sort((p, q) => ANCHOR[p].y - ANCHOR[q].y)) {
      const n = buildStation(key);
      nodes[key] = n;
      n.g.addEventListener("click", () => select(key, true));
      n.g.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(key, true); } });
      s.append(n.g);
    }
    const pl = svg("g", { class: "packets" });
    for (let i = 0; i < 4; i++) { const c = svg("circle", { class: "packet", r: 7, cx: -50, cy: -50 }); pl.append(c); packets.push(c); }
    s.append(pl);
    return s;
  }

  function build() {
    const legend = el("div", { class: "studio-legend", "aria-label": "Durum açıklaması" },
      ["thinking", "answering", "transferring", "done", "error"].map((k) => el("span", { class: "lg lg-" + k }, el("i"), LABEL[k])));
    hintEl = el("div", { class: "studio-hint muted", text: "Bir istasyona tıklayarak son özetini ve istatistiklerini görün." });
    cardEl = el("section", { class: "studio-card", "aria-live": "polite" });
    rootEl = el("div", { class: "studio" }, legend, buildScene(), el("aside", { class: "studio-side" }, cardEl, hintEl));
  }

  function select(key, byUser) {
    selected = key; if (byUser) userPicked = true;
    for (const [k, n] of Object.entries(nodes)) n.g.classList.toggle("selected", k === key);
    renderCard();
  }

  function renderCard() {
    if (!view || !input) return;
    const key = selected || "console";
    const s = view.stations[key];
    const sm = lastSummary(input.messages, key);
    const sx = stats(input.messages, key);
    const dl = el("dl", { class: "stat-grid" });
    const add = (k, v) => dl.append(el("div", {}, el("dt", { text: k }), el("dd", { text: v })));
    if (key === "user") { add("Gönderilen görev", sx.count - sx.interjects); add("Araya girme", sx.interjects); }
    else {
      add(key === "console" ? "Ortak karar" : "Yanıt sayısı", `${sx.completed}/${sx.count}`);
      add("Ortalama süre", sx.avgMs ? fmtSec(sx.avgMs) : "—"); add("Son süre", sx.lastMs ? fmtSec(sx.lastMs) : "—");
      add("Toplam karakter", sx.chars); add("Hata", sx.errors);
    }
    cardEl.replaceChildren(
      el("div", { class: "card-head" }, el("h3", { text: NAME[key] }), el("span", { class: "chip st-" + s.status, text: LABEL[s.status] })),
      el("div", { class: "card-sum" }, el("div", { class: "muted", text: sm ? "Son özet · " + sm.meta : "Son özet" }),
        el("p", { text: sm ? sm.text : "Henüz bir çıktı yok." })),
      dl);
  }

  function setStatusClass(key, status) {
    const n = nodes[key], cls = "s-" + status;
    if (n.cls !== cls) { n.g.classList.remove(n.cls); n.g.classList.add(cls); n.cls = cls; }
  }

  function paintBubbles() {
    if (!view) return;
    const now = Date.now();
    for (const key of Object.keys(nodes)) {
      const b = bubbleText(key, view.stations[key], now);
      nodes[key].t1.textContent = b.title; nodes[key].t2.textContent = b.detail;
    }
  }

  function paintStatic() {
    for (const key of Object.keys(nodes)) setStatusClass(key, view.stations[key].status);
    const tr = view.transfer;
    for (const [k, l] of Object.entries(links)) {
      const [a, b] = k.split(">");
      l.classList.toggle("active", !!tr && ((tr.from === a && tr.to === b) || (tr.from === b && tr.to === a)));
    }
    if (!userPicked) {
      const act = AGENTS.find((p) => ["thinking", "answering"].includes(view.stations[p].status));
      const want = view.stations.console.status === "preparing" ? "console" : (act || (view.stations.console.status === "done" ? "console" : selected || "console"));
      if (want !== selected) select(want, false);
    }
  }

  function movePackets(t) {
    const tr = view && view.transfer;
    packets.forEach((c, i) => {
      if (!tr || !ANCHOR[tr.from] || !ANCHOR[tr.to]) { c.setAttribute("class", "packet hidden"); return; }
      const g = geom(tr.from, tr.to);
      const f = reduceMotion ? (i + 1) / (packets.length + 1) : ((t / 1100) + i / packets.length) % 1;
      const e = f < 0.5 ? 2 * f * f : 1 - Math.pow(-2 * f + 2, 2) / 2;  // yumuşak ivme
      const [x, y] = bez(g, e);
      c.setAttribute("cx", x.toFixed(1));
      c.setAttribute("cy", (y - Math.sin(f * Math.PI) * 18).toFixed(1));
      c.setAttribute("class", "packet " + tr.reason);
    });
  }

  function tick(t) {
    if (!running) return;
    movePackets(t);
    if (t - lastSlow > 250) { lastSlow = t; paintBubbles(); }
    raf = requestAnimationFrame(tick);
  }

  function update(inp) {
    input = inp;
    if (!rootEl) build();
    const roster = inp.agents ? new Set(inp.agents.filter((a) => a.is_active).map((a) => a.provider)) : null;
    view = derive(inp.messages, inp.run, Date.now(), roster);
    paintStatic(); paintBubbles(); movePackets(performance.now()); renderCard();
  }
  function resume() {
    if (running) return; running = true;
    if (reduceMotion) timer = setInterval(() => { paintBubbles(); movePackets(0); }, 500);
    else raf = requestAnimationFrame(tick);
  }
  function pause() { running = false; cancelAnimationFrame(raf); clearInterval(timer); }
  function rootNode() { if (!rootEl) build(); return rootEl; }

  root.Studio = Object.assign({ root: rootNode, update, resume, pause }, API);
})(typeof window !== "undefined" ? window : globalThis);
