/* AI War Room istemcisi. Saf Vanilla JS. Model ciktisi ASLA HTML olarak yorumlanmaz (yalniz textContent). */
"use strict";

const PROVIDERS = ["gemini", "claude", "chatgpt"];
const AGENT_SET = new Set(PROVIDERS);
const isAgent = (s) => AGENT_SET.has(s);
const AVATAR_TEXT = { gemini: "G", claude: "C", chatgpt: "GPT" };  // ChatGPT ve Claude ayni bas harfi paylasmasin
const DATIVE = { gemini: "Gemini'ye", claude: "Claude'a", chatgpt: "ChatGPT'ye" };
const SENDER_LABEL = { user: "User", gemini: "Gemini", claude: "Claude", chatgpt: "ChatGPT", system: "System" };
const CATEGORY_LABEL = { consensus: "Uzlaşı", disagreement: "Anlaşmazlık", risk: "Risk", solution: "Çözüm", open_question: "Açık Soru" };
const RUN_LABEL = { running: "Çalışıyor", paused: "Duraklatıldı", waiting_for_user: "Kullanıcı onayı bekleniyor", completed: "Tamamlandı", aborted: "Durduruldu", error: "Hata", interrupted: "Kesildi" };
const LIVE_RUN = new Set(["running", "paused", "waiting_for_user"]);
const ACTIVE_MSG = new Set(["queued", "sending", "generating"]);
const SOLUTION_CATS = new Set(["solution", "consensus"]);

const state = {
  rooms: [], roomId: null, agents: [], tabs: [], messages: [], decisions: [], tabScan: null,
  run: null, progress: null, logs: [], view: "decision", jump: false, openMarks: new Set(),
  ws: null, pending: new Map(), seq: 0, retry: 0,
  roleTemplates: [], workspace: null, openDetail: new Set(), launchInfo: null, openTerminalPref: false,
};

const $ = (id) => document.getElementById(id);
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
function toast(text, kind = "") {
  const t = h("div", { class: "toast " + kind, text });
  $("toasts").append(t);
  setTimeout(() => t.remove(), kind === "err" ? 7000 : 4000);
}
function fmtTime(d) {
  const p = (n, w = 2) => String(n).padStart(w, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}
function addLog(level, text, when) {
  state.logs.push({ t: when || new Date(), level, text });
  if (state.logs.length > 1500) state.logs.splice(0, state.logs.length - 1500);
  scheduleRender();
}
let rafPending = false;
function scheduleRender() {
  if (rafPending) return;
  rafPending = true;
  requestAnimationFrame(() => { rafPending = false; renderStatus(); renderView(); renderRunBar(); renderComposer(); });
}

/* ---------------- WebSocket ---------------- */
function setConn(stateName, label) {
  const c = $("connState"); c.dataset.state = stateName; c.querySelector("span").textContent = label;
}
function connect() {
  const token = document.querySelector('meta[name="session-token"]').content;
  setConn("connecting", "bağlanıyor…");
  const ws = new WebSocket(`ws://${location.host}/ws`);
  state.ws = ws;
  ws.onopen = () => ws.send(JSON.stringify({ type: "auth", token }));   // 3 sn icinde ilk mesaj
  ws.onmessage = (ev) => {
    let m; try { m = JSON.parse(ev.data); } catch { return; }
    if (m.event === "ready") { state.retry = 0; setConn("up", "bağlı"); onReady(); }
    else if (m.event) onEvent(m.event, m.data || {});
    else if (m.id != null && state.pending.has(m.id)) { state.pending.get(m.id)(m); state.pending.delete(m.id); }
  };
  ws.onclose = (ev) => {
    setConn("down", ev.code === 4401 ? "kimlik doğrulama başarısız (sayfayı yenileyin)" : "bağlantı yok");
    for (const [, res] of state.pending) res({ ok: false, error: "bağlantı koptu" });
    state.pending.clear();
    if (ev.code !== 4401) setTimeout(connect, Math.min(1000 * 2 ** state.retry++, 10000));
  };
}
function call(cmd, params = {}, timeoutMs = 60000) {
  return new Promise((resolve, reject) => {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return reject(new Error("bağlantı yok"));
    const id = ++state.seq;
    const timer = setTimeout(() => { state.pending.delete(id); reject(new Error("zaman aşımı")); }, timeoutMs);
    state.pending.set(id, (m) => { clearTimeout(timer); m.ok ? resolve(m.data) : reject(new Error(m.error)); });
    state.ws.send(JSON.stringify({ id, cmd, ...params }));
  });
}
async function safe(promise, okMsg) {
  try { const r = await promise; if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, "err"); addLog("err", "Komut hatası: " + e.message); return null; }
}

/* ---------------- canli olaylar ---------------- */
function onEvent(ev, d) {
  if (ev === "message" && d.room_id === state.roomId) {
    if (!state.messages.some((m) => m.id === d.id)) {
      state.messages.push(d);
      if (d.sender_type !== "user") addLog(d.sender_type === "system" ? "warn" : "info", `${SENDER_LABEL[d.sender_type] || d.sender_type}${d.kind === "final_decision" ? " (ortak karar sentezi)" : ""} → ${d.status}${d.round_number ? " · tur " + d.round_number : ""}${d.sender_type === "system" ? ": " + d.raw_content : ""}`);
    }
    scheduleRender();
  } else if (ev === "message_update") {
    const m = state.messages.find((x) => x.id === d.id);
    if (!m) return;
    const prev = m.status;
    Object.assign(m, d);
    if (d.status && d.status !== prev) {
      const bad = ["failed", "completion_uncertain", "send_uncertain", "interrupted"].includes(d.status);
      addLog(bad ? "err" : "info", `${SENDER_LABEL[m.sender_type]} · ${prev} → ${d.status}${m.latency_ms ? " (" + (m.latency_ms / 1000).toFixed(1) + " sn)" : ""}`);
    }
    if (d.error_detail) addLog("warn", `${SENDER_LABEL[m.sender_type]}: ${d.error_detail}`);
    scheduleRender();
  } else if (ev === "run_status" && d.room_id === state.roomId) {
    state.run = { id: d.run_id, status: d.status };
    addLog(d.status === "error" ? "err" : "info", "Çalışma: " + (RUN_LABEL[d.status] || d.status));
    if (!LIVE_RUN.has(d.status)) toast("Çalışma: " + (RUN_LABEL[d.status] || d.status), d.status === "error" ? "err" : "");
    scheduleRender();
  } else if (ev === "progress" && d.room_id === state.roomId) {
    state.progress = { run_id: d.run_id, total: d.total, step: d.step };
    if (d.phase) addLog("info", d.phase === "synthesis" ? "Ortak karar sentezi başlıyor" : `Adım ${d.step}/${d.total}: ${SENDER_LABEL[d.provider]}`);
    scheduleRender();
  } else if (ev === "agent_state" && d.room_id === state.roomId) {
    const a = state.agents.find((x) => x.provider === d.provider);
    if (a) { a.provider_state = d.state; renderAgents(); }
    addLog(d.state === "ready" ? "info" : "warn", `${SENDER_LABEL[d.provider]} durumu: ${d.state}`);
    if (d.state !== "ready") toast(`${SENDER_LABEL[d.provider]}: ${d.state}`, "warn");
    scheduleRender();
  } else if (ev === "decision_added" && d.room_id === state.roomId) {
    if (!state.decisions.some((x) => x.id === d.id)) state.decisions.push(d);
    renderMemory();
    addLog("info", d.decision_type === "goal" ? "Hedef eklendi" : `Karar işaretlendi: ${CATEGORY_LABEL[d.category] || d.category}`);
  } else if (ev === "decision_removed" && d.room_id === state.roomId) {
    state.decisions = state.decisions.filter((x) => x.id !== d.id); renderMemory();
    addLog("info", "Hedef silindi");
  } else if (ev === "room_deleted") {
    afterRoomRemoved(d.room_id);   // başka bir istemci sildiyse listeyi yenile / açık odayı kapat
  } else if (ev === "convergence") {
    toast("Modeller ortak noktada yakınsadı / tekrar başladı", "warn");
    addLog("warn", "Yakınsama/tekrar tespit edildi; ortak karara geçiliyor");
  }
}
async function onReady() { await loadRooms(); if (state.roomId) await openRoom(state.roomId); }

/* ---------------- odalar ---------------- */
async function loadRooms() {
  const r = await safe(call("list_rooms")); if (!r) return;
  state.rooms = r.rooms; renderRooms();
}
function renderRooms() {
  const ul = $("roomList"); ul.replaceChildren();
  if (!state.rooms.length) ul.append(h("li", { class: "muted", text: "Henüz oda yok." }));
  for (const r of state.rooms) {
    ul.append(h("li", { class: r.id === state.roomId ? "active" : "", onclick: () => openRoom(r.id) },
      h("span", { class: "nm", text: r.name }),
      h("button", { class: "icon-btn room-del", type: "button", title: "Odayı sil", "aria-label": "Odayı sil: " + r.name,
        onclick: (e) => { e.stopPropagation(); deleteRoom(r); } }, "×")));
  }
}
const removedHandled = new Set();
function clearRoom() {  // açık oda silindi ve hiç oda kalmadı: boş oda seçim ekranı
  Object.assign(state, { roomId: null, agents: [], tabs: [], messages: [], decisions: [], tabScan: null, run: null, progress: null,
    logs: [], workspace: null, launchInfo: null, openDetail: new Set(), openMarks: new Set(), roleTemplates: state.roleTemplates });
  $("roomTitle").textContent = "Oda seçilmedi"; $("sharedCtx").value = "";
  for (const el of ["sharedCtx", "btnSaveCtx", "btnScan", "btnExport", "goalText", "btnAddGoal", "btnArchitect"]) $(el).disabled = true;
  renderRooms(); renderTabs(); renderAgents(); renderMemory(); scheduleRender();
}
async function afterRoomRemoved(id) {
  if (removedHandled.has(id)) return;   // hem yanıt hem olay gelir: bir kez işle
  removedHandled.add(id);
  await loadRooms();
  if (state.roomId === id) { if (state.rooms.length) await openRoom(state.rooms[0].id); else clearRoom(); }
}
function confirmDelete(room) {
  return new Promise((resolve) => {
    const dlg = $("delDialog");
    $("delName").textContent = room.name;
    let confirmed = false;
    dlg.onclose = () => resolve(confirmed);
    $("delCancel").onclick = () => dlg.close();
    $("delForm").onsubmit = (e) => { e.preventDefault(); confirmed = true; dlg.close(); };
    dlg.showModal();
    $("delCancel").focus();   // varsayılan odak İptal: yanlışlıkla Enter silmesin
  });
}
async function deleteRoom(room) {
  if (!(await confirmDelete(room))) return;
  const r = await safe(call("delete_room", { room_id: room.id }));
  if (!r) return;
  toast(`"${room.name}" silindi (${r.deleted.messages} mesaj, ${r.deleted.decisions} karar/hedef)`);
  await afterRoomRemoved(room.id);
}
function historyLogs(messages) {
  const out = [];
  for (const m of messages) {
    if (m.sender_type === "user") continue;
    const bad = ["failed", "completion_uncertain", "send_uncertain", "interrupted"].includes(m.status);
    const lat = m.latency_ms ? ` (${(m.latency_ms / 1000).toFixed(1)} sn)` : "";
    const txt = m.sender_type === "system" ? `Sistem: ${m.raw_content}` :
      `${SENDER_LABEL[m.sender_type] || m.sender_type}${m.kind === "final_decision" ? " (ortak karar)" : ""} · tur ${m.round_number} · ${m.status}${lat}${m.error_detail ? " — " + m.error_detail : ""}`;
    out.push({ t: new Date(m.created_at), level: bad ? "err" : (m.sender_type === "system" || m.error_detail ? "warn" : "info"), text: txt });
  }
  return out;
}
async function openRoom(id) {
  const d = await safe(call("get_room", { room_id: id })); if (!d) return;
  Object.assign(state, { roomId: id, agents: d.agents, tabs: d.tabs, messages: d.messages, decisions: d.decisions, tabScan: null, progress: null,
    run: d.active_run ? { id: d.active_run.id, status: d.active_run.status } : null, jump: true, openMarks: new Set(),
    roleTemplates: d.role_templates || [], workspace: d.room.workspace_path || null, launchInfo: null, openDetail: new Set() });
  state.logs = historyLogs(d.messages);
  $("roomTitle").textContent = d.room.name + (d.room.project_path ? "  ·  " + d.room.project_path : "");
  $("sharedCtx").value = d.room.shared_context || "";
  for (const el of ["sharedCtx", "btnSaveCtx", "btnScan", "btnExport", "goalText", "btnAddGoal", "btnArchitect"]) $(el).disabled = false;
  renderRooms(); renderTabs(); renderAgents(); renderMemory(); scheduleRender();
}

/* ---------------- sekmeler (sol) ---------------- */
function renderTabs() {
  const box = $("tabPanel"); box.replaceChildren();
  if (!state.roomId) return box.append(h("p", { class: "muted", text: "Oda seçip sekmeleri tarayın." }));
  for (const p of PROVIDERS) {
    const scan = state.tabScan?.[p];
    const saved = state.tabs.find((t) => t.provider === p);
    const status = scan?.status || saved?.status || "needs_rebind";
    const url = scan?.url || saved?.tab_url;
    const card = h("div", { class: "tab-card" },
      h("div", { class: "row" }, h("span", { class: "badge " + p, text: SENDER_LABEL[p] }), h("span", { class: "badge st-" + status, text: status })),
      h("div", { class: "tab-url", text: url || "bağlı sekme yok" }),
      agentOff(p) ? h("div", { class: "hint", text: "Ajan devre dışı — Ajan Ayarları'ndan etkinleştirebilirsiniz." }) : null);
    if (status === "needs_rebind") {
      card.append(h("div", { class: "alert-rebind", text: "⚠ Sekme eşleşmesi belirsiz — doğru sekmeyi onaylayın." }));
      for (const c of scan?.candidates || []) {
        card.append(h("div", { class: "cand" },
          h("div", { class: "info" }, h("div", { class: "ttl", text: c.title || "(başlıksız)" }), h("div", { class: "tab-url", text: c.url })),
          h("button", { class: "btn small primary", onclick: () => bindTab(p, c.tab_id) }, "Onayla")));
      }
      if (!scan) card.append(h("p", { class: "muted", text: "Adayları görmek için 'Sekmeleri Tara'." }));
    } else if (status === "disconnected") {
      card.append(h("div", { class: "alert-rebind", text: "Açık sekme bulunamadı. Chrome'da siteyi açıp tekrar tarayın." }));
    }
    box.append(card);
  }
}
async function scanTabs() {
  $("btnScan").disabled = true;
  const r = await safe(call("discover_tabs", { room_id: state.roomId }));
  $("btnScan").disabled = false;
  if (!r) return;
  state.tabScan = r.providers;
  state.tabs = PROVIDERS.map((p) => ({ provider: p, tab_url: r.providers[p].url, tab_title: r.providers[p].title, status: r.providers[p].status }));
  addLog("info", "Sekme taraması: " + PROVIDERS.map((p) => `${p}=${r.providers[p].status}`).join(", "));
  renderTabs(); scheduleRender();
}
async function bindTab(provider, tabId) {
  const r = await safe(call("confirm_rebind", { room_id: state.roomId, provider, tab_id: tabId }), `${SENDER_LABEL[provider]} sekmesi bağlandı`);
  if (!r) return;
  state.tabScan[provider] = { ...state.tabScan[provider], status: "bound", url: r.url, title: r.title, candidates: [] };
  const t = state.tabs.find((x) => x.provider === provider);
  if (t) Object.assign(t, { tab_url: r.url, status: "bound" }); else state.tabs.push({ provider, tab_url: r.url, status: "bound" });
  renderTabs(); scheduleRender();
}

/* ---------------- mesaj govdesi / kartlar ---------------- */
function splitBlocks(text) {
  const parts = []; const re = /```([^\n`]*)\n([\s\S]*?)```/g; let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) parts.push({ t: "text", v: text.slice(last, m.index) });
    parts.push({ t: "code", lang: m[1].trim(), v: m[2].replace(/\n$/, "") });
    last = re.lastIndex;
  }
  if (last < text.length) parts.push({ t: "text", v: text.slice(last) });
  return parts;
}
async function copyText(text, btn) {
  try { await navigator.clipboard.writeText(text); btn.textContent = "Kopyalandı ✓"; }
  catch { btn.textContent = "Kopyalanamadı"; }
  setTimeout(() => (btn.textContent = "Kopyala"), 1500);
}
const INLINE_RE = /(\*\*[^*\n]+\*\*|`[^`\n]+`)/;
function inlineNodes(text) {  // **kalın** ve `kod`: yalnızca DOM düğümleri, HTML yorumlanmaz
  const out = [];
  for (const part of text.split(INLINE_RE)) {
    if (!part) continue;
    if (part.length > 4 && part.startsWith("**") && part.endsWith("**")) out.push(h("strong", { text: part.slice(2, -2) }));
    else if (part.length > 2 && part.startsWith("`") && part.endsWith("`")) out.push(h("code", { class: "inline-code", text: part.slice(1, -1) }));
    else out.push(document.createTextNode(part));
  }
  return out;
}
function textBlocks(text) {
  const blocks = []; let buf = [];
  const flush = () => { const s = buf.join("\n").trim(); if (s) blocks.push(h("p", {}, inlineNodes(s))); buf = []; };
  for (const line of text.split("\n")) {
    const m = /^\s{0,3}#{1,6}\s+(.*)$/.exec(line);
    if (m) { flush(); blocks.push(h("h4", { class: "md-h" }, inlineNodes(m[1]))); } else buf.push(line);
  }
  flush();
  return blocks;
}
function bodyNode(raw, status) {
  const body = h("div", { class: "msg-body" });
  for (const p of splitBlocks(raw || "")) {
    if (p.t === "text") body.append(...textBlocks(p.v));
    else {
      const btn = h("button", { class: "btn small", onclick: (e) => copyText(p.v, e.currentTarget) }, "Kopyala");
      body.append(h("div", { class: "code" }, h("div", { class: "code-head" }, h("span", { text: p.lang || "metin" }), btn), h("pre", {}, h("code", { text: p.v }))));
    }
  }
  if (!body.children.length && ACTIVE_MSG.has(status)) body.append(h("p", { class: "muted", text: "Yanıt bekleniyor…" }));
  return body;
}
function markControl(m) {
  const sel = h("select", { "aria-label": "Karar kategorisi" }, Object.entries(CATEGORY_LABEL).map(([k, v]) => h("option", { value: k }, v)));
  if (m.kind === "final_decision") sel.value = "solution";
  const open = state.openMarks.has(m.id);
  const pick = h("div", { class: "mark-pick", hidden: !open }, sel,
    h("button", { class: "btn small primary", onclick: async () => { if (await safe(call("mark_decision", { message_id: m.id, category: sel.value }), "Karar işaretlendi")) { pick.hidden = true; state.openMarks.delete(m.id); } } }, "Kaydet"));
  return h("div", { class: "msg-foot" }, h("button", { class: "btn small", onclick: () => { pick.hidden = !pick.hidden; pick.hidden ? state.openMarks.delete(m.id) : state.openMarks.add(m.id); } }, "Karar Olarak İşaretle"), pick);
}
function messageCard(m, { mark = true } = {}) {
  const final = m.kind === "final_decision";
  const node = h("article", { class: "msg s-" + m.sender_type + (final ? " final" : ""), "data-id": m.id },
    h("div", { class: "msg-head" },
      h("span", { class: "badge " + m.sender_type, text: SENDER_LABEL[m.sender_type] || m.sender_type }),
      final ? h("span", { class: "chip completed", text: "Ortak Karar" }) : null,
      m.round_number ? h("span", { class: "dim", text: "Tur " + m.round_number }) : null,
      m.sender_type !== "user" && m.sender_type !== "system" ? h("span", { class: "chip " + m.status, text: m.status }) : null,
      m.summary_content && m.summary_content !== m.raw_content ? h("span", { class: "chip", title: "Sonraki ajana özet aktarıldı", text: "özetlendi" }) : null,
      m.latency_ms ? h("span", { class: "meta", text: (m.latency_ms / 1000).toFixed(1) + " sn" }) : null),
    bodyNode(m.raw_content, m.status));
  if (m.error_detail) node.append(h("div", { class: "msg-err", text: "⚠ " + m.error_detail }));
  if (mark && m.sender_type !== "system" && !ACTIVE_MSG.has(m.status) && (m.raw_content || "").trim()) node.append(markControl(m));
  return node;
}

/* ---------------- durum rozetleri + ilerleme ---------------- */
function runLive() { return state.run && LIVE_RUN.has(state.run.status); }
function activeMsg() {
  if (!runLive()) return null;
  return [...state.messages].reverse().find((m) => m.run_id === state.run.id && (isAgent(m.sender_type)) && ACTIVE_MSG.has(m.status)) || null;
}
function setPill(el, text, kind) { el.textContent = text; el.dataset.kind = kind; }
function renderStatus() {
  const act = activeMsg();
  for (const p of PROVIDERS) {
    const el = $("pill" + p[0].toUpperCase() + p.slice(1));
    const tab = state.tabs.find((t) => t.provider === p);
    const agent = state.agents.find((a) => a.provider === p);
    const label = SENDER_LABEL[p];
    if (!state.roomId) setPill(el, `${label}: —`, "idle");
    else if (agent && !agent.is_active) setPill(el, `${label}: Devre dışı`, "idle");
    else if (act && act.sender_type === p) setPill(el, act.kind === "final_decision" ? "Ortak Karar Hazırlanıyor..." : `${label} Yanıtlıyor...`, "busy");
    else if (agent && agent.provider_state === "rate_limited") setPill(el, `${label}: Kota sınırı`, "warn");
    else if (!tab || tab.status !== "bound") setPill(el, `${label}: Bağlı değil`, "err");
    else if (state.run?.status === "waiting_for_user") setPill(el, `${label}: Onay bekliyor`, "warn");
    else setPill(el, `${label}: Bağlı`, "ok");
  }
  const ph = $("pillPhase");
  const st = state.run?.status;
  if (!state.roomId) setPill(ph, "—", "idle");
  else if (act) setPill(ph, act.kind === "final_decision" ? "Ortak Karar Hazırlanıyor..." : `${SENDER_LABEL[act.sender_type]} Yanıtlıyor...`, "busy");
  else if (st && LIVE_RUN.has(st)) setPill(ph, RUN_LABEL[st], "warn");
  else if (st === "completed") setPill(ph, "Tamamlandı", "ok");
  else if (st === "error" || st === "aborted") setPill(ph, RUN_LABEL[st], "err");
  else setPill(ph, "Hazır", "idle");

  const box = $("progress");
  const show = !!state.run && (LIVE_RUN.has(st) || st === "completed");
  box.hidden = !show; if (!show) return;
  const total = state.progress?.run_id === state.run.id ? state.progress.total : 0;
  const done = state.messages.filter((m) => m.run_id === state.run.id && (isAgent(m.sender_type)) && !ACTIVE_MSG.has(m.status)).length;
  box.classList.toggle("indeterminate", !total && st !== "completed");
  const pct = st === "completed" ? 100 : total ? Math.min(100, Math.round((done / total) * 100)) : 0;
  $("progressFill").style.width = pct + "%";
  $("progressLabel").textContent = st === "completed" ? "tamamlandı" : total ? `${Math.min(done, total)}/${total} adım` : "sürüyor…";
}

/* ---------------- ana gorunumler ---------------- */
function viewBuilder() {
  if (!state.roomId) return h("div", { class: "empty", text: "Bir oda seçin veya yeni oda oluşturun." });
  return { decision: decisionView, flow: flowView, compare: compareView, logs: logsView }[state.view]();
}
function renderView() {
  const v = $("view");
  if (state.view === "studio" && state.roomId && window.Studio) {  // kalıcı SVG sahne: yeniden kurulmaz, güncellenir
    const node = Studio.root();
    if (v.firstChild !== node) { v.replaceChildren(node); v.scrollTop = 0; }
    Studio.update({ messages: state.messages, run: state.run, agents: state.agents });
    Studio.resume();
    state.jump = false;
    return;
  }
  if (window.Studio) Studio.pause();
  const prev = v.scrollTop;
  const stick = v.scrollHeight - v.scrollTop - v.clientHeight < 140;
  const node = viewBuilder();
  v.replaceChildren(node);
  const follow = state.view === "flow" || state.view === "logs";
  if (state.jump) { v.scrollTop = follow ? v.scrollHeight : 0; state.jump = false; }
  else v.scrollTop = follow && stick ? v.scrollHeight : prev;
}

/* ---------------- Karardan uygulamaya: VS Code + Claude Code ---------------- */
function implSection(latest) {
  const wrap = h("div", { class: "impl" });
  const ws = state.workspace;
  wrap.append(h("h4", { class: "impl-title", text: "Uygulamaya Geçir (VS Code + Claude Code)" }));
  wrap.append(h("div", { class: "impl-ws" }, h("span", { class: "muted", text: "Proje klasörü:" }),
    h("code", { class: "inline-code", text: ws || "henüz seçilmedi" }),
    h("button", { class: "icon-btn", title: "Klasör Değiştir", "aria-label": "Klasör Değiştir", onclick: () => chooseWorkspace() }, "📁")));
  const busy = !!state.launching;
  wrap.append(h("div", { class: "impl-actions" },
    h("div", { class: "impl-opt" },
      h("button", { class: "btn big impl-btn", disabled: busy, onclick: () => launchImpl("prepare") }, "Sadece Hazırla & Panoya Kopyala"),
      h("p", { class: "hint", text: ".warroom_task.md oluşturur, promptu panoya kopyalar ve klasörü VS Code'da açar. Dilediğiniz zaman Claude Code paneline yapıştırırsınız." })),
    h("div", { class: "impl-opt" },
      h("button", { class: "btn primary big impl-btn", disabled: busy, onclick: () => launchImpl("send") }, "VS Code Claude Code'a Doğrudan Gönder"),
      h("p", { class: "hint", text: "Klasörü VS Code'da açar, Claude Code panelini açıp promptu otomatik gönderir (harici terminal açılmaz). Bu sırada VS Code öne gelir; birkaç saniye klavyeye dokunmayın. Pencere doğrulanamazsa hiçbir tuş gönderilmez." }))));
  if (latest.implementation_prompt) {
    wrap.append(h("details", { class: "impl-preview" }, h("summary", { text: "Uygulama promptunu göster" }),
      h("pre", { class: "impl-pre" }, h("code", { text: latest.implementation_prompt })),
      h("p", { class: "hint", text: "Bu metin model çıktısıdır; Claude Code'a vermeden önce gözden geçirin. Claude Code dosya değişiklikleri için kendi izin istemlerini gösterir." })));
  } else wrap.append(h("p", { class: "hint", text: "Bu karar için uygulama promptu üretilmemiş." }));
  const info = state.launchInfo;
  if (info) {
    const box = h("div", { class: "impl-info" }, h("p", { text: info.message }));
    for (const w of info.warnings || []) box.append(h("p", { class: "msg-err", text: "⚠ " + w }));
    box.append(h("p", { class: "dim", text: info.task_file }));
    wrap.append(box);
  }
  return wrap;
}
function manualWorkspace() {
  return new Promise((resolve) => {
    const dlg = $("wsDialog");
    $("wsPath").value = state.workspace || "";
    dlg.onclose = () => resolve(false);
    $("wsCancel").onclick = () => dlg.close();
    $("wsForm").onsubmit = async (e) => {
      e.preventDefault();
      const r = await safe(call("set_workspace", { room_id: state.roomId, path: $("wsPath").value }));
      if (r) { state.workspace = r.workspace_path; scheduleRender(); dlg.onclose = null; dlg.close(); resolve(true); }
    };
    dlg.showModal(); $("wsPath").focus();
  });
}
async function chooseWorkspace() {  // sunucuda yerel klasör seçici açılır; olmazsa yol elle girilir
  toast("Klasör seçici açıldı (görev çubuğunda/ön planda olabilir)…");
  const r = await safe(call("pick_workspace", { room_id: state.roomId }, 600000));
  if (!r || r.cancelled) return false;
  if (r.unavailable) { toast(r.message + " — yolu elle girin.", "warn"); return manualWorkspace(); }
  state.workspace = r.workspace_path; toast("Proje klasörü: " + r.workspace_path); scheduleRender();
  return true;
}
async function launchImpl(mode = "prepare") {
  if (state.launching) return;
  if (!state.workspace && !(await chooseWorkspace())) return;
  const params = { room_id: state.roomId, mode };
  state.launching = true; scheduleRender();
  try {
    if (mode === "send") toast("VS Code öne getiriliyor — birkaç saniye klavyeye dokunmayın…");
    let r = await safe(call("launch_implementation", params, 150000));
    if (r && r.needs_workspace) {
      toast(r.reason, "warn");
      if (!(await chooseWorkspace())) return;
      r = await safe(call("launch_implementation", params, 150000));
    }
    if (!r) return;
    state.launchInfo = r;
    const warn = (r.warnings && r.warnings.length) || (mode === "send" && !r.sent);
    addLog(warn ? "warn" : "info", (mode === "send" ? "Claude Code'a gönderim: " : "Uygulama hazırlandı: ") + r.message);
    toast(mode === "send" ? (r.sent ? "Prompt Claude Code'a gönderildi" : "Gönderim tamamlanamadı: ayrıntı kartta") : "Hazır: VS Code / pano / .warroom_task.md", warn ? "warn" : "");
  } finally { state.launching = false; scheduleRender(); }
}

function decisionView() {
  const wrap = h("div");
  const finals = state.messages.filter((m) => m.kind === "final_decision");
  const latest = finals[finals.length - 1];
  if (latest) {
    const pending = ACTIVE_MSG.has(latest.status);
    const failed = !pending && latest.status !== "completed";
    const card = h("section", { class: "decision-card" + (pending ? " pending" : "") },
      h("div", { class: "decision-head" }, h("h1", { text: pending ? "Ortak Karar hazırlanıyor…" : "Ortak Karar / Nihai Çözüm" }),
        h("span", { class: "chip " + latest.status, text: latest.status }),
        latest.latency_ms ? h("span", { class: "dim", text: (latest.latency_ms / 1000).toFixed(1) + " sn" }) : null),
      bodyNode(latest.raw_content, latest.status));
    if (failed) card.append(h("div", { class: "decision-note", text: "Ortak karar tamamlanamadı: " + (latest.error_detail || latest.status) }));
    else if (latest.error_detail) card.append(h("div", { class: "decision-note", text: "⚠ " + latest.error_detail }));
    if (!pending && (latest.raw_content || "").trim()) {
      const copy = h("button", { class: "btn", onclick: (e) => copyText(latest.raw_content, e.currentTarget) }, "Kopyala");
      const accept = h("button", { class: "btn primary", onclick: () => safe(call("mark_decision", { message_id: latest.id, category: "solution" }), "Kabul edilen çözümlere eklendi") }, "Çözüm Olarak Kabul Et");
      card.append(h("div", { class: "msg-foot" }, accept, copy), markControl(latest));
      card.append(implSection(latest));
    }
    wrap.append(card);
    for (const old of finals.slice(0, -1).reverse()) {
      wrap.append(h("details", { class: "older" }, h("summary", { text: "Önceki ortak karar · " + fmtTime(new Date(old.created_at)) }), messageCard(old, { mark: false })));
    }
    return wrap;
  }
  const act = activeMsg();
  if (runLive()) {
    wrap.append(h("section", { class: "decision-card pending" },
      h("div", { class: "decision-head" }, h("h1", { text: "Tartışma sürüyor…" })),
      h("p", { class: "muted", text: "Ortak karar, tur(lar) bittikten sonra Claude tarafından sentezlenecek ve burada görünecek." }),
      act ? h("div", {}, h("p", { class: "muted", text: `${SENDER_LABEL[act.sender_type]} şu an yanıtlıyor — canlı önizleme:` }), bodyNode(act.raw_content, act.status)) : null));
    return wrap;
  }
  const lastAgent = [...state.messages].reverse().find((m) => (isAgent(m.sender_type)) && m.status === "completed");
  if (lastAgent) {
    wrap.append(h("section", { class: "decision-card" },
      h("div", { class: "decision-head" }, h("h1", { text: "Son Yanıt" }), h("span", { class: "badge " + lastAgent.sender_type, text: SENDER_LABEL[lastAgent.sender_type] })),
      h("p", { class: "muted", text: "Bu çalışmada ortak karar üretilmedi. Ortak karar yalnızca Otonom modda (2+ tur) sentezlenir." }),
      bodyNode(lastAgent.raw_content, lastAgent.status)));
    return wrap;
  }
  return h("div", { class: "empty", text: "Henüz bir tartışma yok. Aşağıdan soruyu yazıp Otonom modda gönderin; ortak karar burada görünecek." });
}

/* ---------------- Toplantı Odası (Tartışma Akışı) ---------------- */
function agentOf(p) { return state.agents.find((a) => a.provider === p); }
function agentOff(p) { const a = agentOf(p); return !!a && !a.is_active; }
function roleShort(p) {
  const a = agentOf(p); if (!a) return "";
  const t = state.roleTemplates.find((x) => x.id === a.role_key);
  if (t && t.id !== "custom") return t.short;
  const n = (a.role_name || "").trim();
  return !n || n.toLowerCase() === (SENDER_LABEL[p] || "").toLowerCase() ? "" : n;
}
function agentBadge(p) { const r = roleShort(p); return r ? `${SENDER_LABEL[p]} • ${r}` : (SENDER_LABEL[p] || p); }
function activeAgents() { return state.agents.filter((a) => isAgent(a.provider) && a.is_active); }
function quickSummary(raw) {  // eski kayıtlar için istemci tarafı yedek özet: ilk 2-3 cümle
  const t = (raw || "").replace(/```[\s\S]*?```/g, " ").replace(/[*`#>]+/g, "").replace(/\s+/g, " ").trim();
  const sents = t.match(/[^.!?…]+[.!?…]+(\s|$)/g) || [t];
  const out = sents.slice(0, 3).join(" ").trim();
  return out.length > 340 ? out.slice(0, 337).trimEnd() + "…" : out;
}
function liveTail(raw) {
  const t = (raw || "").replace(/```[\s\S]*?(```|$)/g, " ").replace(/[*`#>]+/g, "").replace(/\s+/g, " ").trim();
  return t.length > 220 ? "…" + t.slice(-220) : t;
}
function replyTarget(m) {
  const idx = state.messages.indexOf(m);
  for (let i = idx - 1; i >= 0; i--) {
    const x = state.messages[i];
    if (x.run_id !== m.run_id) break;
    if (isAgent(x.sender_type) && x.sender_type !== m.sender_type && x.status === "completed") return `↩ ${DATIVE[x.sender_type]} yanıt`;
  }
  return "↩ Kullanıcı görevine yanıt";
}
function toggleDetail(id) {
  state.openDetail.has(id) ? state.openDetail.delete(id) : state.openDetail.add(id);
  scheduleRender();
}
function meetingBubble(m) {
  const active = ACTIVE_MSG.has(m.status);
  const final = m.kind === "final_decision";
  const open = state.openDetail.has(m.id);
  const order = state.agents.filter((a) => isAgent(a.provider)).map((a) => a.provider);
  const side = order.indexOf(m.sender_type) % 2 === 1 ? "right" : "left";
  const summary = active ? liveTail(m.raw_content) : (m.meeting_summary || quickSummary(m.raw_content));
  const hasText = (m.raw_content || "").trim().length > 0;
  const hasCode = /```/.test(m.raw_content || "");
  const btn = !active && hasText
    ? h("button", { class: "btn small detail-btn", "aria-expanded": String(open), onclick: () => toggleDetail(m.id) }, open ? "Detayı Kapat" : "Detayı Aç") : null;
  const head = h("div", { class: "meet-head" },
    h("span", { class: "badge " + m.sender_type, text: agentBadge(m.sender_type) }),
    final ? h("span", { class: "chip completed", text: "Ortak Karar" }) : h("span", { class: "reply", text: replyTarget(m) }),
    m.status !== "completed" ? h("span", { class: "chip " + m.status, text: m.status }) : null,
    m.latency_ms ? h("span", { class: "dim", text: (m.latency_ms / 1000).toFixed(1) + " sn" }) : null, btn);
  const bubble = h("div", { class: "meet-bubble s-" + m.sender_type + (final ? " final" : "") + (active ? " live" : ""), "data-id": m.id }, head,
    open ? null : h("p", { class: "meet-sum", text: summary || (active ? "Konuşuyor…" : "(boş yanıt)") }),
    hasCode && !open ? h("div", { class: "meet-note", text: "💻 Yanıt kod bloğu içeriyor — ‘Detayı Aç’" }) : null,
    m.error_detail ? h("div", { class: "msg-err", text: "⚠ " + m.error_detail }) : null,
    open ? h("div", { class: "meet-detail" }, bodyNode(m.raw_content, m.status), markControl(m)) : null);
  return h("div", { class: "meet-row " + side }, h("div", { class: "avatar " + m.sender_type, "aria-hidden": "true", text: AVATAR_TEXT[m.sender_type] || (SENDER_LABEL[m.sender_type] || "?")[0] }), bubble);
}
function flowView() {
  const wrap = h("div", { class: "meeting" });
  if (!state.messages.length) return h("div", { class: "empty", text: "Henüz mesaj yok." });
  const seated = activeAgents();
  wrap.append(h("div", { class: "meet-table" }, h("span", { class: "muted", text: "Toplantı masası:" }),
    seated.map((a) => h("span", { class: "badge " + a.provider, text: agentBadge(a.provider) }))));
  let key = null;
  for (const m of state.messages) {
    if (m.sender_type === "system") { wrap.append(h("div", { class: "meet-system", text: "Sistem: " + m.raw_content })); continue; }
    if (m.sender_type === "user") {
      const t = (m.raw_content || "").trim();
      wrap.append(h("div", { class: "meet-user" }, h("span", { class: "badge user", text: "Kullanıcı" }), h("span", { class: "txt", text: t.length > 420 ? t.slice(0, 417) + "…" : t })));
      continue;
    }
    const k = m.kind === "final_decision" ? "final" : "r" + m.round_number;
    if (k !== key) { key = k; wrap.append(h("div", { class: "round-head", text: k === "final" ? "Ortak Karar Sentezi" : `Tur ${m.round_number}` })); }
    wrap.append(meetingBubble(m));
  }
  return wrap;
}

function compareView() {
  const seated = activeAgents().map((a) => a.provider);
  const agentMsgs = state.messages.filter((m) => isAgent(m.sender_type));
  if (!agentMsgs.length) return h("div", { class: "empty", text: "Karşılaştırılacak yanıt yok." });
  const cols = seated.length ? seated : PROVIDERS.filter((p) => agentMsgs.some((m) => m.sender_type === p));
  const grid = h("div", { class: "compare" }, cols.map((p) => h("div", { class: "col-title" }, h("span", { class: "badge " + p, text: agentBadge(p) }))));
  grid.style.gridTemplateColumns = `repeat(${cols.length}, minmax(0, 1fr))`;
  const rounds = [...new Set(agentMsgs.map((m) => m.round_number))].sort((a, b) => a - b);
  for (const r of rounds) {
    grid.append(h("div", { class: "round-head", text: `Tur ${r}` }));
    for (const p of cols) {
      const cell = h("div", { class: "cell" });
      const ms = agentMsgs.filter((m) => m.round_number === r && m.sender_type === p);
      if (!ms.length) cell.append(h("div", { class: "cell-empty", text: "—" }));
      for (const m of ms) cell.append(messageCard(m, { mark: false }));
      grid.append(cell);
    }
  }
  return grid;
}

function logsView() {
  if (!state.logs.length) return h("div", { class: "empty", text: "Henüz kayıt yok." });
  const wrap = h("div", { class: "logs" });
  for (const l of [...state.logs].sort((a, b) => a.t - b.t)) {
    wrap.append(h("div", { class: "log-row " + l.level }, h("span", { class: "t", text: fmtTime(l.t) }), h("span", { class: "lv", text: l.level }), h("span", { class: "tx", text: l.text })));
  }
  return wrap;
}

/* ---------------- kontrol cubugu / girdi ---------------- */
function renderRunBar() {
  const bar = $("runBar"), st = state.run?.status;
  bar.hidden = !runLive(); if (bar.hidden) return;
  bar.dataset.status = st;
  $("runStateText").textContent = RUN_LABEL[st] || st;
  $("btnPause").hidden = st !== "running";
  $("btnResume").hidden = st === "running";
  $("btnResumeAccept").hidden = st !== "waiting_for_user";
}
function renderComposer() {
  const off = !state.roomId || runLive();
  $("prompt").disabled = off; $("btnSend").disabled = off;
  $("prompt").placeholder = runLive() ? "Çalışma sürüyor — 'Araya Gir' çubuğunu kullanın." : "Ortak mesaj… (Ctrl+Enter ile gönder)";
}
async function sendPrompt() {
  let prompt = $("prompt").value.trim(); if (!prompt) return;
  const [mode, arg] = $("modeSel").value.split(":"); const params = { room_id: state.roomId, mode };
  if (mode === "autonomous") params.rounds = Number(arg);
  if (mode === "targeted" && !new RegExp("@" + arg + "\\b", "i").test(prompt)) prompt = `@${arg} ${prompt}`;
  params.prompt = prompt;
  const r = await safe(call("start_run", params)); if (!r) return;
  $("prompt").value = ""; state.run = { id: r.run_id, status: "running" }; state.progress = null;
  addLog("info", `Çalışma başlatıldı (${$("modeSel").selectedOptions[0].textContent})`);
  scheduleRender();
}

/* ---------------- sag sutun ---------------- */
function renderAgents() {
  const box = $("agentBoxes"); box.replaceChildren();
  const tpls = state.roleTemplates.length ? state.roleTemplates : [{ id: "custom", label: "Özel Rol", short: "", instruction: "" }];
  for (const a of state.agents) {
    if (!isAgent(a.provider)) continue;
    const act = h("input", { type: "checkbox", "aria-label": `${SENDER_LABEL[a.provider]} aktif` }); act.checked = !!a.is_active;
    const sel = h("select", { "aria-label": "Rol şablonu" }, tpls.map((t) => h("option", { value: t.id }, t.label)));
    sel.value = tpls.some((t) => t.id === a.role_key) ? a.role_key : "custom";
    const custom = h("input", { type: "text", maxlength: "100", placeholder: "Özel rol adı (örn. Donanım Uzmanı)", value: a.role_key === "custom" ? (a.role_name || "") : "" });
    const extra = h("textarea", { rows: "3", placeholder: "Kısa özel talimat (isteğe bağlı)…" }); extra.value = a.system_prompt || "";
    const hint = h("p", { class: "hint role-hint" });
    const sync = () => { const t = tpls.find((x) => x.id === sel.value) || {}; custom.hidden = sel.value !== "custom"; hint.textContent = t.instruction || "Rolü ve talimatı kendiniz yazın."; };
    sel.onchange = sync; sync();
    box.append(h("div", { class: "agent-box" + (a.is_active ? "" : " off") },
      h("div", { class: "agent-head" }, h("label", { class: "check agent-toggle" }, act, " Aktif"), h("span", { class: "badge " + a.provider, text: SENDER_LABEL[a.provider] }),
        h("span", { class: "grow" }), h("span", { class: "badge st-" + a.provider_state, text: a.is_active ? a.provider_state : "devre dışı" })),
      h("label", { text: "Rol" }), sel, custom, hint,
      h("label", { text: "Ek talimat" }), extra,
      h("div", { class: "foot" }, h("span", { class: "muted", text: a.is_active ? "Turlara katılır" : "Turlarda atlanır" }),
        h("button", { class: "btn small", onclick: async () => {
          const r = await safe(call("update_agent_role", { room_id: state.roomId, provider: a.provider, role_key: sel.value, role_name: custom.value, system_prompt: extra.value, is_active: act.checked }), "Kaydedildi");
          if (r) { Object.assign(a, r.agent); renderAgents(); renderTabs(); scheduleRender(); }
        } }, "Kaydet"))));
  }
}
function memItem(d) {
  const src = state.messages.find((m) => m.id === d.message_id);
  return h("li", {}, h("span", { class: "badge cat-" + d.category, text: CATEGORY_LABEL[d.category] || d.category }),
    src ? h("span", { class: "dim", text: "  " + (SENDER_LABEL[src.sender_type] || src.sender_type) }) : null,
    h("div", { class: "txt", text: d.content }));
}
function goalItem(g) {
  return h("li", { class: "goal" }, h("div", { class: "txt", text: g.content }),
    h("button", { class: "icon-btn", title: "Hedefi sil", "aria-label": "Hedefi sil", onclick: () => safe(call("delete_goal", { goal_id: g.id })) }, "×"));
}
function renderMemory() {
  const fill = (id, items, empty) => {
    const ul = $(id); ul.replaceChildren();
    if (!items.length) return ul.append(h("li", { class: "muted", text: empty }));
    for (const d of [...items].reverse()) ul.append(memItem(d));
  };
  const goals = state.decisions.filter((d) => d.decision_type === "goal");
  const marked = state.decisions.filter((d) => d.decision_type !== "goal");
  const ul = $("memGoals"); ul.replaceChildren();
  if (!goals.length) ul.append(h("li", { class: "muted", text: "Henüz hedef yok." }));
  for (const g of goals) ul.append(goalItem(g));
  fill("memSolutions", marked.filter((d) => SOLUTION_CATS.has(d.category)), "Henüz kabul edilen çözüm yok.");
  fill("memNotes", marked.filter((d) => !SOLUTION_CATS.has(d.category)), "Henüz teknik not yok.");
}
async function exportMd() {
  const r = await safe(call("export_markdown", { room_id: state.roomId })); if (!r) return;
  const url = URL.createObjectURL(new Blob([r.markdown], { type: "text/markdown;charset=utf-8" }));
  const a = h("a", { href: url, download: r.filename }); document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000); toast("Rapor indirildi: " + r.filename);
}

/* ---------------- Gorev & Baglam Mimari (v2.0) ---------------- */
const arch = { plan: null, busy: false };
function archError(msg) { const e = $("archError"); e.textContent = msg || ""; e.hidden = !msg; }
function archReset() {
  archError("");
  arch.plan = null; $("archPreview").hidden = true; $("archApply").disabled = true; $("archRoles").replaceChildren();
}
function archRoleRow(r) {
  const tpls = state.roleTemplates.length ? state.roleTemplates : [{ id: "custom", label: "Özel Rol" }];
  const use = h("input", { type: "checkbox", "aria-label": SENDER_LABEL[r.provider] + " için rolü uygula" }); use.checked = true;
  const sel = h("select", { "aria-label": "Rol şablonu" }, tpls.map((t) => h("option", { value: t.id }, t.label)));
  sel.value = tpls.some((t) => t.id === r.role_key) ? r.role_key : "custom";
  const name = h("input", { type: "text", maxlength: "100", placeholder: "Özel rol adı", "aria-label": "Özel rol adı" }); name.value = r.role_name || "";
  const extra = h("input", { type: "text", maxlength: "4000", class: "arch-role-extra", placeholder: "Ek talimat", "aria-label": "Ek talimat" }); extra.value = r.system_prompt || "";
  const sync = () => { name.hidden = sel.value !== "custom"; }; sel.onchange = sync; sync();
  const row = h("div", { class: "arch-role" }, h("label", { class: "check" }, use, " " + (SENDER_LABEL[r.provider] || r.provider)),
    h("span", {}, sel), name, extra);
  row.collect = () => use.checked ? { provider: r.provider, role_key: sel.value, role_name: name.value, system_prompt: extra.value } : null;
  return row;
}
function archShow(plan) {
  arch.plan = plan;
  $("archContext").value = plan.context; $("archGoals").value = plan.goals.join("\n"); $("archPrompt").value = plan.prompt;
  const box = $("archRoles"); box.replaceChildren();
  if (plan.roles.length) box.append(h("h4", { text: "Ajan rolleri" }));
  for (const r of plan.roles) box.append(archRoleRow(r));
  archError(""); $("archPreview").hidden = false; $("archApply").disabled = false;
}
function openArchitect() {
  if (!state.roomId) return;
  const sel = $("archAgent"); sel.replaceChildren();
  for (const p of PROVIDERS) {
    const bound = state.tabs.some((t) => t.provider === p && t.status === "bound");
    sel.append(h("option", { value: p }, SENDER_LABEL[p] + (bound ? "" : " (bağlı değil)")));
  }
  const first = PROVIDERS.find((p) => state.tabs.some((t) => t.provider === p && t.status === "bound"));
  sel.value = first || "gemini";
  archReset(); $("architectDialog").showModal(); $("archRequest").focus();
}
async function archConvert() {
  const request = $("archRequest").value.trim();
  if (!request) return toast("Önce isteğinizi yazın", "err");
  if (arch.busy) return;
  arch.busy = true; $("archConvert").disabled = true; $("archConvert").textContent = "Dönüştürülüyor… (ajan yanıtı bekleniyor)";
  try {
    archError("");
    try {
      const r = await call("architect_plan", { room_id: state.roomId, provider: $("archAgent").value, request }, 200000);
      archShow(r.plan);
      if (r.fresh_chat === false) toast("Uyarı: yeni sohbet açılamadı; ajan sekmesindeki eski geçmiş sonucu etkileyebilir", "err");
    } catch (e) {
      $("archPreview").hidden = true; $("archApply").disabled = true;
      archError("Plan oluşturulamadı: " + e.message); addLog("err", "Görev Mimarı: " + e.message);
    }
  } finally { arch.busy = false; $("archConvert").disabled = false; $("archConvert").textContent = "Teknik Plana Dönüştür"; }
}
async function archApply() {
  const roles = [...$("archRoles").querySelectorAll(".arch-role")].map((row) => row.collect()).filter(Boolean);
  const goals = $("archGoals").value.split("\n").map((x) => x.trim()).filter(Boolean);
  const r = await safe(call("architect_apply", { room_id: state.roomId, context: $("archContext").value, goals, roles }), "Plan odaya uygulandı");
  if (!r) return;
  $("sharedCtx").value = r.shared_context;
  for (const a of r.agents) { const cur = state.agents.find((x) => x.provider === a.provider); if (cur) Object.assign(cur, a); }
  if (!runLive()) $("prompt").value = $("archPrompt").value;
  renderAgents(); renderTabs(); scheduleRender();
  $("architectDialog").close();
}
$("btnArchitect").onclick = openArchitect;
$("archConvert").onclick = archConvert;
$("archApply").onclick = archApply;
$("archClose").onclick = () => $("architectDialog").close();

/* ---------------- baglantilar ---------------- */
for (const t of document.querySelectorAll(".tab")) {
  t.onclick = () => {
    state.view = t.dataset.view; state.jump = true;
    for (const x of document.querySelectorAll(".tab")) { const on = x === t; x.classList.toggle("active", on); x.setAttribute("aria-selected", String(on)); }
    renderView();
  };
}
$("btnNewRoom").onclick = () => { $("roomForm").reset(); $("roomDialog").showModal(); $("roomName").focus(); };
$("roomCancel").onclick = () => $("roomDialog").close();
$("roomForm").onsubmit = async (e) => {
  e.preventDefault();
  const r = await safe(call("create_room", { name: $("roomName").value, workspace_path: $("roomPath").value, shared_context: $("roomCtx").value }));
  $("roomDialog").close(); if (r) { await loadRooms(); await openRoom(r.room_id); }
};
$("btnScan").onclick = scanTabs;
$("btnSaveCtx").onclick = () => safe(call("update_room_context", { room_id: state.roomId, shared_context: $("sharedCtx").value }), "Hedefler / bağlam kaydedildi");
$("btnExport").onclick = exportMd;
$("goalForm").onsubmit = async (e) => {
  e.preventDefault(); const t = $("goalText").value.trim(); if (!t || !state.roomId) return;
  if (await safe(call("add_goal", { room_id: state.roomId, content: t }))) $("goalText").value = "";
};
$("composer").onsubmit = (e) => { e.preventDefault(); sendPrompt(); };
$("prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendPrompt(); } });
$("btnPause").onclick = () => safe(call("pause_run", { run_id: state.run.id }));
$("btnStop").onclick = () => safe(call("stop_run", { run_id: state.run.id }));
$("btnResume").onclick = () => safe(call("resume_run", { run_id: state.run.id }));
$("btnResumeAccept").onclick = () => safe(call("resume_run", { run_id: state.run.id, accept_uncertain: true }));
$("interjectForm").onsubmit = async (e) => {
  e.preventDefault(); const t = $("interjectText").value.trim(); if (!t || !state.run) return;
  if (await safe(call("interject", { run_id: state.run.id, text: t }), "Mesaj bir sonraki adımda eklenecek")) $("interjectText").value = "";
};

connect();
scheduleRender();
