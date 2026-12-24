"use strict";
// Universal Search — front end. Same API as before; only the UI changed.

const $ = (id) => document.getElementById(id);
const PAGE_SIZES = [10, 20, 50, 100]; // rows per page; the first is the default
const MARK_START = "\x02";
const MARK_END = "\x03";
const STATUS_LABEL = { done: "text ready", pending: "waiting", failed: "failed", needs_ocr: "needs OCR", skipped: "skipped" };
const STATUS_FILTER_LABEL = { failed: "Failed", needs_ocr: "Needs OCR", pending: "Waiting", skipped: "Skipped" };

const ICONS = {
  open: '<path d="M14 3h7v7"/><path d="M10 14 21 3"/><path d="M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  text: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path d="M8 13h8M8 17h5"/>',
};

// Per-viewer conveniences only; the app works the same if storage is blocked.
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* ignore */ } },
};

const savedPageSize = Number(store.get("us.pageSize", String(PAGE_SIZES[0])));
const state = {
  page: 1,
  pageSize: PAGE_SIZES.includes(savedPageSize) ? savedPageSize : PAGE_SIZES[0],
  type: "",
  status: "",
  view: store.get("us.view", "list"),
  viewChosen: store.get("us.viewChosen", "") === "1",
  mode: store.get("us.mode", "auto"),
  modeAvailable: false,
};

let searchSeq = 0;
let debounce = null;
let pollTimer = null;
let wasRunning = false;
let semTimer = null;
let semWasBusy = false;
let lastIndex = null;
let lastSem = null;
let rootCount = 0;
let autoscanInfo = null;
let toastTimer = null;

/* ---------- helpers ---------- */

async function api(path, options) {
  const headers = new Headers(options?.headers || {});
  if (options?.method && options.method !== "GET") headers.set("X-Universal-Search", "1");
  const res = await fetch(path, {...options, headers});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}
const postJSON = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;
  return e;
}

function icon(name) {
  const t = document.createElement("template");
  t.innerHTML = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name]}</svg>`;
  return t.content.firstChild;
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / 1024 / 1024).toFixed(1) + " MB";
}

function formatDate(iso) {
  if (!iso) return "";
  const d = new Date(iso.slice(0, 10) + "T00:00:00");
  if (isNaN(d)) return iso.slice(0, 10);
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

const n = (x) => Number(x || 0).toLocaleString();
const plural = (x, word) => `${n(x)} ${word}${x === 1 ? "" : "s"}`;

function dirOf(path) {
  const i = Math.max(path.lastIndexOf("\\"), path.lastIndexOf("/"));
  return i > 0 ? path.slice(0, i) : path;
}

function isoDay(d) {
  const p = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

// Put text into an element, turning the server's match markers into <mark>. No innerHTML.
function setMarked(target, text) {
  target.replaceChildren();
  let inMark = false;
  let buf = "";
  const flush = () => {
    if (!buf) return;
    if (inMark) target.appendChild(el("mark", "", buf));
    else target.appendChild(document.createTextNode(buf));
    buf = "";
  };
  for (const ch of text || "") {
    if (ch === MARK_START) { flush(); inMark = true; }
    else if (ch === MARK_END) { flush(); inMark = false; }
    else buf += ch;
  }
  flush();
}

function typeLabel(f) {
  return { image: "Image", pdf: "PDF", document: "Document" }[f.type] || f.type;
}

function toast(msg, isError = false) {
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast" + (isError ? " error" : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, isError ? 7000 : 4000);
}

async function act(path, label) {
  try { await api(path, { method: "POST" }); }
  catch (e) { toast(`${label}: ${e.message}`, true); }
}

function openManage(focusId) {
  const m = $("manage");
  m.open = true;
  m.scrollIntoView({ behavior: "smooth", block: "start" });
  if (focusId) setTimeout(() => $(focusId).focus(), 350);
}

/* ---------- results ---------- */

function buildResult(f) {
  const item = el("article", "result" + (f.missing ? " missing" : ""));
  const enc = encodeURIComponent(f.path);
  const open = () => { if (!f.missing) act("/api/open?path=" + enc, "Open"); };

  const thumb = el("div", "thumb " + f.type);
  thumb.title = f.missing ? "File is missing" : "Open";
  const fallback = () => { thumb.textContent = (f.ext || "").replace(".", "").toUpperCase(); };
  if (f.type === "image") {
    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = "/api/thumb?path=" + enc;
    img.addEventListener("error", () => { img.remove(); fallback(); });
    thumb.appendChild(img);
  } else {
    fallback();
  }
  thumb.addEventListener("click", open);

  const body = el("div", "body");
  const titleRow = el("div", "title-row");
  const title = el("button", "title");
  title.type = "button";
  title.title = f.missing ? f.name : "Open " + f.name;
  setMarked(title, f.name_hl || f.name);
  title.addEventListener("click", open);
  titleRow.appendChild(title);

  // Only flag things that need attention; "text ready" on every row was noise.
  if (f.status && f.status !== "done") {
    titleRow.appendChild(el("span", "badge " + f.status, STATUS_LABEL[f.status] || f.status));
  }
  if (f.similarity !== null && f.similarity !== undefined) {
    const sim = el("span", "badge meaning", f.source === "both" ? "text + picture match" : "picture match");
    sim.title = `Similarity ${f.similarity.toFixed(2)} (about 0.25–0.35 is a good match)`;
    titleRow.appendChild(sim);
  }
  if (f.missing) {
    const gone = el("span", "badge missing", "missing");
    gone.title = "The file was deleted or its drive is unplugged. Rescan its folder to update the index.";
    titleRow.appendChild(gone);
  }

  const meta = el("div", "meta");
  const folder = el("span", "folder", dirOf(f.path));
  folder.title = f.path;
  meta.append(folder, el("span", "facts", `${typeLabel(f)} · ${formatSize(f.size)} · ${formatDate(f.modified)}`));
  body.append(titleRow, meta);
  if (f.snippet) {
    const snip = el("div", "snippet");
    setMarked(snip, f.snippet);
    body.appendChild(snip);
  }

  const actions = el("div", "actions");
  const mk = (name, label, fn, disabled) => {
    const b = el("button", "icon-btn");
    b.type = "button";
    b.title = label;
    b.setAttribute("aria-label", `${label}: ${f.name}`);
    b.appendChild(icon(name));
    b.disabled = Boolean(disabled);
    b.addEventListener("click", fn);
    return b;
  };
  actions.append(
    mk("open", "Open", open, f.missing),
    mk("folder", "Show in folder", () => act("/api/reveal?path=" + enc, "Show in folder"), f.missing),
    mk("text", "View extracted text", () => showText(f)),
  );

  item.append(thumb, body, actions);
  return item;
}

function dateRange() {
  const preset = $("datePreset").value;
  if (preset === "custom") return { from: $("dateFrom").value, to: $("dateTo").value };
  if (!preset) return { from: "", to: "" };
  const d = new Date();
  d.setDate(d.getDate() - Number(preset));
  return { from: isoDay(d), to: "" };
}

function searchUrl(offset) {
  const p = new URLSearchParams({ q: $("q").value, sort: $("sort").value, limit: state.pageSize, offset });
  if (state.type) p.set("type", state.type);
  const { from, to } = dateRange();
  if (from) p.set("date_from", from);
  if (to) p.set("date_to", to);
  if (state.status) p.set("status", state.status);
  if (state.modeAvailable && state.mode !== "auto") p.set("mode", state.mode);
  if ($("scope").value) p.set("folder", $("scope").value);
  return "/api/search?" + p.toString();
}

function emptyState(data, hasQuery) {
  const box = el("div", "empty");
  if (hasQuery || state.status || state.type || $("scope").value || $("datePreset").value) {
    box.appendChild(el("strong", "", hasQuery ? `Nothing found for “${$("q").value.trim()}”` : "No files match these filters"));
    box.appendChild(el("span", "", "Try fewer or different words, or clear the filters."));
    const b = el("button", "secondary", "Clear filters");
    b.type = "button";
    b.addEventListener("click", clearAll);
    box.appendChild(b);
  } else {
    box.appendChild(el("strong", "", "Nothing indexed yet"));
    box.appendChild(el("span", "", "Add a folder with your photos, screenshots or documents to start searching."));
    const b = el("button", "primary", "Add a folder");
    b.type = "button";
    b.addEventListener("click", () => openManage("folder"));
    box.appendChild(b);
  }
  return box;
}

// keepPage=false starts again from page 1 (a new search or filter); true stays where the user is.
async function runSearch(keepPage = false) {
  const seq = ++searchSeq;
  const list = $("results");
  const info = $("resultInfo");
  if (!keepPage) state.page = 1;
  list.classList.add("is-loading");
  try {
    const data = await api(searchUrl((state.page - 1) * state.pageSize));
    if (seq !== searchSeq) return data; // a newer search already started
    const pages = Math.max(1, Math.ceil(data.total / state.pageSize));
    if (data.total > 0 && state.page > pages) { // the list got shorter (files removed): go to its last page
      state.page = pages;
      return runSearch(true);
    }
    const hasQuery = $("q").value.trim() !== "";
    list.replaceChildren();
    if (data.total === 0) list.appendChild(emptyState(data, hasQuery));
    for (const f of data.results) list.appendChild(buildResult(f));
    renderPager(data.total);

    let msg = "";
    if (data.total > 0) {
      if (hasQuery) msg = plural(data.total, "result");
      else msg = `${plural(data.total, "file")}${$("sort").value === "oldest" ? ", oldest first" : ", newest first"}`;
    }
    if (data.pending > 0 && (hasQuery || data.total === 0)) {
      msg += `${msg ? " · " : ""}${n(data.pending)} still being indexed, more may appear`;
    }
    if (data.corrected_query) msg += ` · Showing matches for “${data.corrected_query}”`;
    if (data.semantic_error) msg += ` · Picture search unavailable: ${data.semantic_error}`;
    info.textContent = msg;
    info.className = "status";
    renderActiveFilters();
    return data;
  } catch (e) {
    if (seq === searchSeq) { info.textContent = e.message; info.className = "status error"; }
  } finally {
    if (seq === searchSeq) list.classList.remove("is-loading");
  }
}

/* ---------- pagination ---------- */

// Which page buttons to show: first, last, and the pages around the current one, with "…" for gaps.
function pageList(page, pages) {
  if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
  const keep = new Set([1, pages, page - 1, page, page + 1]);
  if (page <= 3) { keep.add(2); keep.add(3); keep.add(4); }
  if (page >= pages - 2) { keep.add(pages - 1); keep.add(pages - 2); keep.add(pages - 3); }
  const nums = [...keep].filter((p) => p >= 1 && p <= pages).sort((a, b) => a - b);
  const out = [];
  nums.forEach((p, i) => {
    if (i) {
      const gap = p - nums[i - 1];
      if (gap === 2) out.push(nums[i - 1] + 1); // a one-page gap shows the page, not "…"
      else if (gap > 2) out.push("…");
    }
    out.push(p);
  });
  return out;
}

function goToPage(page) {
  state.page = Math.max(1, page);
  $("results").scrollIntoView({ behavior: "smooth", block: "start" });
  runSearch(true);
}

function renderPager(total) {
  const pager = $("pager");
  const nav = $("pagerNav");
  nav.replaceChildren();
  pager.hidden = total <= PAGE_SIZES[0]; // a short list needs no pager
  if (pager.hidden) return;

  const size = state.pageSize;
  const pages = Math.ceil(total / size);
  const from = (state.page - 1) * size + 1;
  const to = Math.min(state.page * size, total);
  $("pagerInfo").textContent = `Showing ${n(from)}–${n(to)} of ${n(total)}`;
  $("pageSize").value = String(size);
  if (pages <= 1) return;

  const btn = (label, page, title, { current = false, disabled = false } = {}) => {
    const b = el("button", "", label);
    b.type = "button";
    b.title = title;
    b.setAttribute("aria-label", title);
    if (current) b.setAttribute("aria-current", "page");
    b.disabled = disabled;
    b.addEventListener("click", () => goToPage(page));
    return b;
  };
  nav.appendChild(btn("‹ Prev", state.page - 1, "Previous page", { disabled: state.page <= 1 }));
  for (const p of pageList(state.page, pages)) {
    if (p === "…") nav.appendChild(el("span", "gap", "…"));
    else nav.appendChild(btn(String(p), p, `Page ${p}`, { current: p === state.page }));
  }
  nav.appendChild(btn("Next ›", state.page + 1, "Next page", { disabled: state.page >= pages }));

  if (pages > 7) { // with many pages, let people type the page they want
    const jump = el("input", "jump");
    jump.type = "number";
    jump.min = "1";
    jump.max = String(pages);
    jump.placeholder = "Page";
    jump.setAttribute("aria-label", `Go to page (1 to ${pages})`);
    jump.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const p = parseInt(jump.value, 10);
      if (p >= 1 && p <= pages) goToPage(p);
      else toast(`Enter a page from 1 to ${n(pages)}.`, true);
    });
    nav.appendChild(jump);
  }
}

function scheduleSearch() {
  clearTimeout(debounce);
  debounce = setTimeout(() => runSearch(false), 220);
}

function renderActiveFilters() {
  const box = $("activeFilters");
  box.replaceChildren();
  const add = (label, clear) => {
    const c = el("span", "fchip", label);
    const x = el("button", "", "×");
    x.type = "button";
    x.title = "Remove filter";
    x.setAttribute("aria-label", "Remove filter " + label);
    x.addEventListener("click", () => { clear(); runSearch(false); });
    c.appendChild(x);
    box.appendChild(c);
  };
  if (state.status) add(`Status: ${STATUS_FILTER_LABEL[state.status] || state.status}`, () => { state.status = ""; });
  if (state.modeAvailable && state.mode !== "auto") {
    add(state.mode === "keyword" ? "Text only" : "Pictures only", () => setMode("auto"));
  }
  const any = $("q").value || state.type || state.status || $("datePreset").value || $("scope").value || $("sort").value !== "relevance";
  $("clearBtn").hidden = !any;
}

function clearAll() {
  $("q").value = "";
  $("datePreset").value = "";
  $("dateFrom").value = "";
  $("dateTo").value = "";
  $("customDates").hidden = true;
  $("sort").value = "relevance";
  $("scope").value = "";
  state.status = "";
  setType("");
  $("q").focus();
  runSearch(false);
}

function setType(type) {
  state.type = type;
  document.querySelectorAll(".chip").forEach((c) => {
    const on = c.dataset.type === type;
    c.classList.toggle("active", on);
    c.setAttribute("aria-pressed", String(on));
  });
  // Photos are easier to scan as a grid, unless the user picked a layout themselves.
  if (!state.viewChosen) setView(type === "image" ? "grid" : "list", false);
}

function setView(view, chosen) {
  state.view = view;
  $("results").classList.toggle("grid", view === "grid");
  $("viewList").classList.toggle("active", view === "list");
  $("viewGrid").classList.toggle("active", view === "grid");
  $("viewList").setAttribute("aria-pressed", String(view === "list"));
  $("viewGrid").setAttribute("aria-pressed", String(view === "grid"));
  if (chosen) {
    state.viewChosen = true;
    store.set("us.view", view);
    store.set("us.viewChosen", "1");
  }
}

function setMode(mode) {
  state.mode = mode;
  $("mode").value = mode;
  store.set("us.mode", mode);
}

function filterByStatus(status) {
  state.status = status;
  $("q").value = "";
  setType("");
  window.scrollTo({ top: 0, behavior: "smooth" });
  runSearch(false);
}

async function showText(f) {
  $("dlgTitle").textContent = f.name;
  $("dlgMeta").textContent = "Loading…";
  $("dlgText").textContent = "";
  $("dlgCopy").disabled = true;
  $("textDialog").showModal();
  try {
    const data = await api("/api/content?path=" + encodeURIComponent(f.path));
    const c = data.content;
    if (!c) {
      $("dlgMeta").textContent = `Status: ${STATUS_LABEL[data.status] || data.status}. No text extracted yet.`;
      return;
    }
    const bits = [`Method: ${c.method || "none"}`];
    if (c.engine) bits.push(`engine: ${c.engine}`);
    if (c.pages) bits.push(`${c.pages} page(s)`);
    bits.push(`${(c.length || 0).toLocaleString()} characters`);
    if (c.note) bits.push(c.note);
    if (c.error) bits.push("Error: " + c.error);
    $("dlgMeta").textContent = bits.join(" · ");
    $("dlgText").textContent = c.text || "(no text found)";
    $("dlgCopy").disabled = !c.text;
  } catch (e) {
    $("dlgMeta").textContent = e.message;
  }
}

/* ---------- status pill and stats ---------- */

function renderPill() {
  const pill = $("indexPill");
  const text = $("indexPillText");
  const s = lastIndex;
  const m = lastSem;
  let cls = "";
  let label = "Loading…";
  if (s) {
    const c = s.counts;
    const processed = c.done + c.failed + c.needs_ocr + c.skipped;
    if (s.last_error || (m && m.last_error)) { cls = "error"; label = "Indexing stopped — check"; }
    else if (s.running) { cls = "busy"; label = `Indexing ${s.total ? Math.floor((processed / s.total) * 100) : 0}%`; }
    else if (m && m.download && m.download.running) { cls = "busy"; label = "Downloading model…"; }
    else if (m && m.running) { cls = "busy"; label = `Reading images ${n(m.embedded)}/${n(m.images)}`; }
    else if (c.pending > 0) { cls = "warn"; label = `Paused · ${n(c.pending)} waiting`; }
    else if (s.total === 0) { cls = "warn"; label = "No folders yet"; }
    else { cls = "ok"; label = `${n(s.total)} files · up to date`; }
  }
  pill.className = "pill " + cls;
  text.textContent = label;
}

function renderStats() {
  const box = $("stats");
  box.replaceChildren();
  const s = lastIndex;
  if (!s || !s.total) return;
  const c = s.counts;
  const add = (value, label, status, tone) => {
    const node = el(status ? "button" : "div", "stat" + (tone ? " " + tone : ""));
    if (status) {
      node.type = "button";
      node.title = `Show ${label.toLowerCase()} files in the results`;
      node.addEventListener("click", () => filterByStatus(status));
    }
    node.append(el("b", "", n(value)), el("span", "", label));
    box.appendChild(node);
  };
  add(s.total, "Files indexed");
  add(c.done, "With text");
  if (lastSem && lastSem.ready) add(lastSem.embedded, "Images understood");
  if (c.skipped) add(c.skipped, "Skipped", "skipped");
  if (c.failed) add(c.failed, "Failed", "failed", "bad");
  if (c.needs_ocr) add(c.needs_ocr, "Need OCR", "needs_ocr", "warn");
  if (c.pending) add(c.pending, "Waiting", "pending", "warn");
}

function renderManageSub() {
  const parts = [plural(rootCount, "folder")];
  if (autoscanInfo) parts.push(autoscanInfo.enabled ? `auto-rescan every ${autoscanInfo.minutes} min` : "auto-rescan off");
  $("manageSub").textContent = parts.join(" · ");
}

/* ---------- text indexing ---------- */

function setScanStatus(msg, isError = false) {
  $("status").textContent = msg;
  $("status").className = "status" + (isError ? " error" : "");
}

let etaStart = null;
function etaText(processed, total, running) {
  if (!running) { etaStart = null; return ""; }
  const now = Date.now();
  if (!etaStart) etaStart = { t: now, n: processed };
  const done = processed - etaStart.n;
  const secs = (now - etaStart.t) / 1000;
  if (done < 3 || secs < 15) return " Estimating time left…";
  const mins = (total - processed) / (done / secs) / 60;
  return ` About ${mins < 1 ? "under a minute" : Math.ceil(mins) + " min"} left.`;
}

function renderIndex(s) {
  lastIndex = s;
  const c = s.counts;
  const processed = c.done + c.failed + c.needs_ocr + c.skipped;
  const complete = s.total > 0 && processed >= s.total;
  $("barFill").style.width = (s.total ? (processed / s.total) * 100 : 0) + "%";
  $("barFill").parentElement.classList.toggle("complete", complete && !s.running);

  let text;
  if (!s.total) text = "No files yet. Add a folder to start.";
  else if (s.running) text = `Processing ${n(processed)} of ${n(s.total)} files.`;
  else if (c.pending > 0) text = `Paused with ${n(c.pending)} files waiting.`;
  else text = `All ${n(s.total)} files processed.`;
  text += etaText(processed, s.total, s.running);
  if (s.retrying > 0) text += ` ${n(s.retrying)} will be retried shortly (may be open in another program).`;
  if (s.running && s.pausing) text += " Pausing after the current file…";
  else if (s.running && s.current) text += ` Now: ${s.current}`;
  if (s.last_error) text += ` Stopped by an error: ${s.last_error}`;
  $("indexStatus").textContent = text;
  $("indexStatus").className = "status" + (s.last_error ? " error" : "");
  $("ocrStatus").textContent = s.ocr.available ? `Text in images is read with ${s.ocr.engine}.` : s.ocr.hint;
  $("ocrStatus").className = "status " + (s.ocr.available ? "faint" : "error");

  // Show only the button that makes sense right now.
  const retryable = c.failed + c.needs_ocr;
  $("startBtn").hidden = s.running || c.pending === 0;
  $("startBtn").textContent = processed > 0 ? "Resume" : "Start";
  $("pauseBtn").hidden = !s.running;
  $("pauseBtn").disabled = Boolean(s.pausing);
  $("retryBtn").hidden = s.running || retryable === 0;
  $("retryBtn").textContent = `Retry ${n(retryable)} failed`;

  renderStats();
  renderPill();
}

async function refreshIndex() {
  clearTimeout(pollTimer);
  try {
    const s = await api("/api/index/status");
    renderIndex(s);
    if (!s.running && wasRunning) await runSearch(true); // indexing finished: refresh this page
    wasRunning = s.running;
    pollTimer = setTimeout(refreshIndex, s.running ? 1500 : 30000);
  } catch (e) {
    $("indexStatus").textContent = e.message;
    $("indexStatus").className = "status error";
    pollTimer = setTimeout(refreshIndex, 30000);
  }
}

async function indexAction(path) {
  try { await api(path, { method: "POST" }); } catch (e) { toast(e.message, true); }
  wasRunning = true;
  setTimeout(refreshIndex, 300);
}

async function scanFolder(folder) {
  if (!folder) { setScanStatus("Type the full path of a folder first.", true); $("folder").focus(); return; }
  const wasKnown = [...$("scope").options].some((o) => o.value === folder);
  $("scanBtn").disabled = true;
  setScanStatus(`Scanning ${folder}…`);
  try {
    const d = await postJSON("/api/scan", { folder });
    const msg = `${folder}: ${n(d.count)} files — ${n(d.added)} new, ${n(d.updated)} changed, ${n(d.removed)} removed.` +
      (d.skipped_folders ? ` ${plural(d.skipped_folders, "subfolder")} could not be read.` : "");
    setScanStatus(msg);
    toast(msg);
    if ($("folder").value.trim() === folder) $("folder").value = "";
    await loadRoots();
    // Only jump to the folder's files when it was newly added, not on a rescan.
    if (!wasKnown && [...$("scope").options].some((o) => o.value === d.root)) $("scope").value = d.root;
    await runSearch(false);
    wasRunning = true;
    refreshIndex();
    semWasBusy = true;
    refreshSemantic();
  } catch (e) {
    setScanStatus(e.message, true);
  } finally {
    $("scanBtn").disabled = false;
  }
}

/* ---------- search by meaning (CLIP) ---------- */

const mb = (bytes) => (bytes / 1e6).toFixed(0);

function renderSemantic(s) {
  lastSem = s;
  const d = s.download;
  const settled = s.embedded + s.failed + s.unreadable;
  $("semBar").style.width = (s.images ? (settled / s.images) * 100 : 0) + "%";
  $("semBar").parentElement.hidden = !s.ready && !d.running;
  $("semBar").parentElement.classList.toggle("complete", s.ready && !s.running && s.images > 0 && settled >= s.images);

  let help = "";
  let helpErr = false;
  if (d.running) {
    help = `Downloading ${d.file || "model"} (file ${d.index + 1} of ${d.files || "?"}): ${mb(d.done)} of ${mb(d.total)} MB.`;
    $("semBar").style.width = (d.total ? (d.done / d.total) * 100 : 0) + "%";
  } else if (d.error) {
    help = `Download failed: ${d.error}. Press Download model to resume.`;
    helpErr = true;
  } else if (!s.installed) {
    help = `Optional. Find photos by describing them (e.g. “dog on a beach”), even when they have no text. One-time download of about ${s.approx_mb} MB, then it works offline.`;
  } else if (s.missing_packages.length) {
    help = `Model downloaded, but packages are missing: ${s.missing_packages.join(", ")}. Run: pip install -r requirements-semantic.txt and restart.`;
    helpErr = true;
  }
  $("semHelp").textContent = help;
  $("semHelp").className = "status" + (helpErr ? " error" : "");

  let text = "";
  if (s.ready) {
    text = `${n(s.embedded)} of ${n(s.images)} images understood` + (s.failed ? `, ${n(s.failed)} failed.` : ".");
    if (s.unreadable) text += ` ${n(s.unreadable)} invalid image files skipped.`;
    if (s.running && s.pausing) text += " Pausing after the current image…";
    else if (s.running && s.current) text += ` Now: ${s.current}`;
    else if (s.running) text += " Waiting for text indexing to finish first.";
    else if (settled < s.images) text += " Paused.";
    if (s.skipped) text += ` ${plural(s.skipped, "screenshot")} skipped (their text is searched instead).`;
  }
  if (s.last_error) text += ` Stopped by an error: ${s.last_error}`;
  $("semStatus").textContent = text;
  $("semStatus").className = "status" + (s.last_error ? " error" : "");

  $("semDownloadBtn").hidden = s.installed || d.running;
  $("semDownloadBtn").textContent = d.error ? "Resume download" : `Download model (~${s.approx_mb || 600} MB)`;
  const doc = s.document_model || {};
  $("docDownloadBtn").hidden = doc.ready || doc.downloading;
  $("docModelStatus").textContent = doc.downloading ? "Downloading document model…" : doc.error || (doc.ready ? "Multilingual document model available." : "");
  $("semStartBtn").hidden = !(s.ready || doc.ready) || s.running || (settled >= s.images && s.documents_embedded >= s.documents_total);
  $("semStartBtn").textContent = settled > 0 ? "Resume" : "Start";
  $("semPauseBtn").hidden = !s.running;
  $("semPauseBtn").disabled = Boolean(s.pausing);
  $("semRetryBtn").hidden = !(s.ready || doc.ready) || s.running || (s.failed === 0 && !s.documents_failed);

  state.modeAvailable = Boolean((s.ready || doc.ready) && (s.embedded > 0 || s.documents_embedded > 0));
  if (s.documents_embedded) $("semStatus").textContent += " · " + plural(s.documents_embedded, "document") + " indexed" + (doc.ready ? " with E5" : " (experimental CLIP)");
  if (s.documents_failed) $("semStatus").textContent += " · " + plural(s.documents_failed, "document") + " failed";
  $("modeRow").hidden = !state.modeAvailable;

  renderStats();
  renderPill();
}

async function refreshSemantic() {
  clearTimeout(semTimer);
  try {
    const s = await api("/api/semantic/status");
    renderSemantic(s);
    const busy = s.running || s.download.running || s.document_model?.downloading;
    if (!busy && semWasBusy) await runSearch(true); // new image data: refresh this page
    semWasBusy = busy;
    semTimer = setTimeout(refreshSemantic, busy ? 1500 : 30000);
  } catch (e) {
    $("semStatus").textContent = e.message;
    $("semStatus").className = "status error";
    semTimer = setTimeout(refreshSemantic, 30000);
  }
}

async function semAction(path) {
  try { await api(path, { method: "POST" }); } catch (e) { toast(e.message, true); }
  semWasBusy = true;
  setTimeout(refreshSemantic, 300);
}

/* ---------- settings: skip folders and automatic rescan ---------- */

function renderExcludes(items) {
  const box = $("excludes");
  box.replaceChildren();
  for (const item of items) {
    const chip = el("span", "chipx", item);
    const x = el("button", "", "×");
    x.type = "button";
    x.title = "Stop skipping this folder (rescan to bring its files back)";
    x.setAttribute("aria-label", "Stop skipping " + item);
    x.addEventListener("click", async () => {
      try { await postJSON("/api/settings/exclude", { remove: item }); }
      catch (e) { toast(e.message, true); }
      loadSettings();
    });
    chip.appendChild(x);
    box.appendChild(chip);
  }
}

async function loadSettings() {
  try {
    const s = await api("/api/settings");
    renderExcludes(s.exclude);
    $("watchFiles").checked = Boolean(s.watch_files);
    autoscanInfo = s.autoscan;
    $("autoEnabled").checked = s.autoscan.enabled;
    $("autoMinutes").value = s.autoscan.minutes;
    $("autoMinutes").disabled = !s.autoscan.enabled;
    let text = s.autoscan.enabled
      ? "Checks for new, changed and deleted files while the app is open."
      : "Off. Use Rescan all to look for changes.";
    if (s.autoscan.enabled && s.autoscan.last_run) text += ` Last run: ${s.autoscan.last_run.replace("T", " ").slice(0, 16)}.`;
    if (s.autoscan.last_error) text += ` Last problem: ${s.autoscan.last_error}`;
    $("autoStatus").textContent = text;
    $("autoStatus").className = "status" + (s.autoscan.last_error ? " error" : "");
    renderManageSub();
  } catch (e) {
    $("autoStatus").textContent = e.message;
    $("autoStatus").className = "status error";
  }
}

async function saveAutoscan() {
  const minutes = parseInt($("autoMinutes").value, 10);
  if (!(minutes >= 1 && minutes <= 1440)) { toast("Enter between 1 and 1440 minutes.", true); return; }
  try {
    await postJSON("/api/settings/autoscan", { enabled: $("autoEnabled").checked, minutes });
    toast($("autoEnabled").checked ? `Auto-rescan every ${minutes} min` : "Auto-rescan turned off");
  } catch (e) {
    toast(e.message, true);
  }
  loadSettings();
}

async function addExclude() {
  const value = $("excludeInput").value.trim();
  if (!value) { toast("Type a folder name or a full path to skip.", true); return; }
  try {
    const d = await postJSON("/api/settings/exclude", { add: value });
    $("excludeInput").value = "";
    toast(`Skipping ${value}. ${plural(d.removed, "indexed file")} removed from the index.`);
  } catch (e) {
    toast(e.message, true);
  }
  await loadSettings();
  await loadRoots();
  await runSearch(false);
  refreshIndex();
}

/* ---------- folders, rescan and reset ---------- */

async function loadRoots() {
  try {
    const data = await api("/api/roots");
    rootCount = data.roots.length;
    const scope = $("scope");
    const current = scope.value;
    scope.replaceChildren(new Option("All folders", ""));
    for (const r of data.roots) scope.appendChild(new Option(r.path, r.path));
    scope.value = data.roots.some((r) => r.path === current) ? current : "";

    const box = $("roots");
    box.replaceChildren();
    if (!data.roots.length) box.appendChild(el("p", "status", "No folders added yet."));
    for (const r of data.roots) {
      const row = el("div", "root");
      const info = el("div", "rinfo");
      const path = el("div", "rpath", r.path);
      if (!r.available) {
        const b = el("span", "badge unavailable", "unavailable");
        b.title = "This folder or drive is not reachable right now. Its files stay in the index.";
        path.appendChild(b);
      }
      info.append(path, el("div", "rmeta", `${n(r.files)} files · scanned ${r.last_scan ? r.last_scan.slice(0, 16).replace("T", " ") : "never"}`));
      row.appendChild(info);
      const rescan = el("button", "secondary small", "Rescan");
      rescan.type = "button";
      rescan.disabled = !r.available;
      rescan.addEventListener("click", () => scanFolder(r.path));
      const remove = el("button", "secondary small danger-btn", "Remove");
      remove.type = "button";
      remove.addEventListener("click", () => removeRoot(r));
      row.append(rescan, remove);
      box.appendChild(row);
    }
    renderManageSub();
    return data.roots;
  } catch (e) {
    return [];
  }
}

async function removeRoot(r) {
  if (!confirm(`Remove this folder from the search index?\n\n${r.path}\n\nThe files on disk are not touched.`)) return;
  try {
    const d = await postJSON("/api/roots/remove", { folder: r.path });
    toast(`Removed ${plural(d.removed, "file")} from the index.`);
  } catch (e) {
    toast(e.message, true);
  }
  await loadRoots();
  await runSearch(false);
  refreshIndex();
}

async function rescanAll() {
  $("rescanAllBtn").disabled = true;
  setScanStatus("Rescanning all folders…");
  try {
    const d = await api("/api/rescan", { method: "POST" });
    const parts = d.roots.map((r) =>
      r.unavailable ? `${r.root}: unavailable, left as it was`
        : r.error ? `${r.root}: ${r.error}`
          : `${r.root}: ${n(r.added)} new, ${n(r.updated)} changed, ${n(r.removed)} removed`);
    setScanStatus(parts.length ? parts.join(" · ") : "No folders to rescan yet.");
    await loadRoots();
    await runSearch(false);
    wasRunning = true;
    refreshIndex();
  } catch (e) {
    setScanStatus(e.message, true);
  } finally {
    $("rescanAllBtn").disabled = false;
  }
}

async function resetIndex() {
  if (!confirm("Delete the whole search index and all previews?\n\nYour original files are not touched, but you will need to scan your folders again.")) return;
  $("resetBtn").disabled = true;
  try {
    await api("/api/index/reset", { method: "POST" });
    toast("Index reset. Add a folder to start again.");
  } catch (e) {
    toast(e.message, true);
  } finally {
    $("resetBtn").disabled = false;
  }
  await loadRoots();
  await runSearch(false);
  wasRunning = false;
  refreshIndex();
  refreshSemantic();
}

/* ---------- wiring ---------- */

$("q").addEventListener("input", () => { renderActiveFilters(); scheduleSearch(); });
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { clearTimeout(debounce); runSearch(false); }
  if (e.key === "Escape" && $("q").value) { e.preventDefault(); $("q").value = ""; runSearch(false); }
});
document.addEventListener("keydown", (e) => {
  const tag = (e.target.tagName || "").toLowerCase();
  if (e.key === "/" && !["input", "textarea", "select"].includes(tag) && !$("textDialog").open) {
    e.preventDefault();
    $("q").focus();
    $("q").select();
  }
});

document.querySelectorAll(".chip").forEach((chip) => {
  chip.addEventListener("click", () => { setType(chip.dataset.type); runSearch(false); });
});
$("datePreset").addEventListener("change", () => {
  const custom = $("datePreset").value === "custom";
  $("customDates").hidden = !custom;
  if (custom) $("dateFrom").focus();
  runSearch(false);
});
for (const id of ["dateFrom", "dateTo", "sort", "scope"]) $(id).addEventListener("change", () => runSearch(false));
$("viewList").addEventListener("click", () => setView("list", true));
$("viewGrid").addEventListener("click", () => setView("grid", true));
$("clearBtn").addEventListener("click", clearAll);
$("pageSize").addEventListener("change", () => {
  state.pageSize = Number($("pageSize").value) || PAGE_SIZES[0];
  store.set("us.pageSize", String(state.pageSize));
  runSearch(false);
  $("results").scrollIntoView({ behavior: "smooth", block: "start" });
});
$("indexPill").addEventListener("click", () => openManage());

$("scanBtn").addEventListener("click", () => scanFolder($("folder").value.trim()));
$("folder").addEventListener("keydown", (e) => { if (e.key === "Enter") scanFolder($("folder").value.trim()); });
$("rescanAllBtn").addEventListener("click", rescanAll);
$("resetBtn").addEventListener("click", resetIndex);
$("startBtn").addEventListener("click", () => indexAction("/api/index/start"));
$("pauseBtn").addEventListener("click", () => indexAction("/api/index/pause"));
$("retryBtn").addEventListener("click", () => indexAction("/api/index/retry"));

$("semDownloadBtn").addEventListener("click", () => {
  const size = (lastSem && lastSem.approx_mb) || 600;
  if (confirm(`Download the image-understanding model (about ${size} MB) from huggingface.co?\n\nThis is the only download the app makes. After it finishes, everything runs offline.`)) {
    semAction("/api/semantic/download");
  }
});
$("semStartBtn").addEventListener("click", () => semAction("/api/semantic/start"));
$("semPauseBtn").addEventListener("click", () => semAction("/api/semantic/pause"));
$("semRetryBtn").addEventListener("click", () => semAction("/api/semantic/retry"));
$("mode").addEventListener("change", () => { setMode($("mode").value); runSearch(false); });

$("autoEnabled").addEventListener("change", saveAutoscan);
$("autoMinutes").addEventListener("change", saveAutoscan);
$("excludeAdd").addEventListener("click", addExclude);
$("excludeInput").addEventListener("keydown", (e) => { if (e.key === "Enter") addExclude(); });

$("dlgClose").addEventListener("click", () => $("textDialog").close());
$("dlgCopy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("dlgText").textContent); toast("Text copied"); }
  catch { toast("Could not copy. Select the text and press Ctrl+C.", true); }
});

(async () => {
  setView(state.viewChosen ? state.view : "list", false);
  $("mode").value = state.mode;
  $("pageSize").value = String(state.pageSize);
  await loadRoots();
  loadSettings();
  const data = await runSearch(false);
  // First run: open setup. Already indexed: keep the search front and centre.
  $("manage").open = !(data && data.total > 0);
  refreshIndex();
  refreshSemantic();
})();


$("duplicateScan").addEventListener("click", async () => {
  const button = $("duplicateScan"), output = $("duplicateResults");
  button.disabled = true;
  output.textContent = "Checking identical file contents…";
  try {
    const data = await api("/api/duplicates/scan", {method: "POST"});
    output.replaceChildren(el("p", "status", plural(data.groups.length, "duplicate group")));
    for (const group of data.groups) {
      const list = el("ul", "status");
      for (const file of group.files) list.appendChild(el("li", "", file.path));
      output.appendChild(list);
    }
  } catch (e) { output.textContent = e.message; }
  finally { button.disabled = false; }
});

window.addEventListener("pywebviewready", async () => {
  $("browseFolder").hidden = false;
  $("browseFolder").addEventListener("click", async () => {
    const folder = await window.pywebview.api.choose_folder();
    if (folder) $("folder").value = folder;
  });
  const roots = await api("/api/roots");
  if (!roots.roots.length) {
    $("manage").open = true;
    $("status").textContent = "First setup: choose a folder using Browse, then select Add & scan. Only selected folders are indexed.";
    $("setupDialog").showModal();
    let chosen = "";
    $("setupChoose").onclick = async () => {
      const folder = await window.pywebview.api.choose_folder();
      if (folder) {
        chosen = folder;
        $("setupPath").textContent = folder;
        $("setupIndex").disabled = false;
      }
    };
    $("setupSkip").onclick = () => $("setupDialog").close();
    $("setupIndex").onclick = () => {
      $("setupDialog").close();
      $("folder").value = chosen;
      scanFolder(chosen);
    };
  }
});
$("watchFiles").addEventListener("change", async () => {
  try { await api("/api/settings/watch?enabled=" + $("watchFiles").checked, {method: "POST"}); }
  catch (e) { toast(e.message, true); }
});

$("docDownloadBtn").addEventListener("click", () => semAction("/api/semantic/document/download"));
