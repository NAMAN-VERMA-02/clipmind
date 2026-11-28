// clipmind ui. All clip text is set with textContent, never as markup.
// The token arrives in the URL fragment (never sent to the server). Strip it from the address bar and history,
// and keep it for this tab only so a reload still works.
let token = new URLSearchParams(location.hash.slice(1)).get("t") || "";
try {
  if (token) sessionStorage.setItem("t", token);
  else token = sessionStorage.getItem("t") || "";
} catch { /* storage blocked: a reload will need the printed link again */ }
history.replaceState(null, "", location.pathname);

const $ = (id) => document.getElementById(id);
const el = { main: $("main"), q: $("q"), list: $("list"), bars: $("bars"), stack: $("stack"), notice: $("notice"),
  detail: $("detail"), count: $("count"), lock: $("lock"), held: $("held"), live: $("live") };
const reduced = matchMedia("(prefers-reduced-motion: reduce)");

const state = { phase: "locked", reason: "start", items: [], sel: -1, query: "", asking: null, copied: null,
  seq: 0, idleMinutes: 10, lastActive: Date.now() };
let searchTimer = 0, copiedTimer = 0, copiedTimer2 = 0, poll = 0;

// --- api ---------------------------------------------------------------------------------------------------

class ApiError extends Error {
  constructor(status, data) { super(data.message || data.error || "request failed"); this.status = status; this.data = data; }
}

async function api(path, body) {
  let res;
  try {
    res = await fetch(path, { method: body ? "POST" : "GET", cache: "no-store",
      headers: body ? { "X-Token": token, "Content-Type": "application/json" } : { "X-Token": token },
      body: body ? JSON.stringify(body) : undefined });
  } catch {
    throw new ApiError(0, { error: "unreachable" });
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data);
  if (path !== "/api/state") state.lastActive = Date.now(); // the server's idle clock ignores the state poll too
  return data;
}

// --- tiny dom helpers --------------------------------------------------------------------------------------

const ICONS = {
  text: ["M4 6h16", "M4 12h16", "M4 18h10"],
  code: ["M8 7l-5 5 5 5", "M16 7l5 5-5 5"],
  link: ["M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1", "M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"],
  copy: ["M9 9h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H9a1 1 0 0 1-1-1V10a1 1 0 0 1 1-1z", "M5 15V5a1 1 0 0 1 1-1h10"],
  trash: ["M4 7h16", "M9 7V4h6v3", "M6 7l1 13h10l1-13"],
  check: ["M5 12.5l4.5 4.5L19 7"],
  spinner: ["M12 3a9 9 0 1 0 9 9"],
};

function icon(name) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("icon", `i-${name}`);
  for (const d of ICONS[name]) {
    const p = document.createElementNS(NS, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

function h(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  node.append(...kids);
  return node;
}

function ago(ms) {
  const s = Math.max(0, (Date.now() - ms) / 1000);
  for (const [unit, size] of [["d", 86400], ["h", 3600], ["m", 60]]) if (s >= size) return `${Math.floor(s / size)}${unit}`;
  return "now";
}

const KIND_LABEL = { text: "Text", code: "Code", link: "Link" };
const mono = (kind) => kind !== "text";

// --- motion ------------------------------------------------------------------------------------------------
// CSS carries hovers and presses. These helpers carry what CSS can't: FLIP on lists, number tweens, view transitions.

const EASE = "cubic-bezier(.16, 1, .3, 1)";
const T_FAST = 120, T_MED = 220, T_SLOW = 420;
const still = () => reduced.matches;

function flip(oldRects, animateNew) {
  if (still()) return;
  const bounds = el.list.getBoundingClientRect();
  for (const row of el.list.children) {
    const r = row.getBoundingClientRect();
    if (r.bottom < bounds.top || r.top > bounds.bottom) continue; // only what is on screen
    const old = oldRects.get(row.id);
    if (old) {
      const dy = old.top - r.top;
      if (Math.abs(dy) > 1) row.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: T_MED, easing: EASE });
    } else if (animateNew) {
      row.animate([{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }], { duration: T_MED, easing: EASE });
    }
  }
}

function transition(update) {
  if (still() || !document.startViewTransition || state.phase === "unlocking") return update();
  document.startViewTransition(update);
}

let shownCount = 0, countFrame = 0;
function setCount(n) {
  cancelAnimationFrame(countFrame);
  const from = shownCount, t0 = performance.now();
  const text = (v) => `${v} clip${v === 1 ? "" : "s"}`;
  if (still() || n === from) { shownCount = n; return void (el.count.textContent = text(n)); }
  const step = (now) => {
    const p = Math.min(1, (now - t0) / T_SLOW);
    shownCount = Math.round(from + (n - from) * (1 - (1 - p) ** 3));
    el.count.textContent = text(shownCount);
    if (p < 1) countFrame = requestAnimationFrame(step);
  };
  countFrame = requestAnimationFrame(step);
}

// --- phases ------------------------------------------------------------------------------------------------

function setPhase(phase, reason = state.reason) {
  Object.assign(state, { phase, reason });
  el.main.dataset.phase = phase;
  const open = phase === "unlocked";
  el.q.disabled = !open;
  el.lock.hidden = !open;
  if (!open) {
    el.q.value = "";
    state.query = "";
    state.items = [];
    state.sel = -1;
    state.asking = null;
    el.list.replaceChildren();
    el.count.textContent = "";
    shownCount = 0;
    el.held.textContent = "";
    fillBars();
    renderDetail();
  }
  renderNotice();
}

function fillBars() {
  el.bars.hidden = false;
  el.bars.replaceChildren(...Array.from({ length: 16 }, () => h("li", { class: "row" },
    h("i", { class: "sq" }), h("i", { class: "bar" }), h("i", { class: "t" }))));
}

function notice(mode, title, body, ...actions) {
  const n = el.notice;
  n.className = `notice show ${mode}`;
  n.replaceChildren(h("div", { class: "box" }, h("h2", {}, title), ...(Array.isArray(body) ? body : [body]), ...actions));
}

function renderNotice() {
  const { phase, reason } = state;
  if (phase === "unlocked") {
    if (state.items.length) return void (el.notice.className = "notice");
    return state.query ? renderNoResults() : renderEmpty();
  }
  const unlock = h("button", { class: "btn brass", type: "button", onclick: unlockNow }, "Unlock with Windows Hello");
  if (phase === "unlocking") {
    return notice("over", "Waiting for Windows Hello", h("p", {}, "Approve the prompt with your PIN, face or fingerprint."),
      h("button", { class: "btn brass spinning", type: "button", disabled: "" }, icon("spinner"), "Unlock with Windows Hello"));
  }
  if (phase === "failed") {
    return notice("over", "Windows Hello didn't unlock the history",
      [h("p", { class: "err" }, state.error), h("p", {}, "The history stays locked. Nothing was read.")],
      h("button", { class: "btn brass", type: "button", onclick: unlockNow }, "Try again"));
  }
  if (phase === "stopped") {
    const idle = reason === "idle";
    return notice("over", idle ? `Locked after ${state.idleMinutes} minute${state.idleMinutes === 1 ? "" : "s"} idle` : "The clipmind ui server stopped",
      [h("p", {}, idle ? "The history was cleared from memory and the server exited." : "This page can't reach it any more."),
        h("p", {}, "Run ", h("code", {}, "clipmind ui"), " again to open a new session.")]);
  }
  notice("over", reason === "manual" ? "Locked" : "History is locked",
    h("p", {}, reason === "manual" ? "Clips were cleared from memory. Unlock to search them again."
      : "Clips stay encrypted until you unlock with Windows Hello. Nothing is shown before that."), unlock);
}

function renderEmpty() {
  notice("inline", "No clips yet",
    [h("p", {}, "Anything you copy appears here once clipmind is capturing. Start it with ", h("code", {}, "clipmind run"), "."),
      h("p", {}, "Secrets, such as passwords, keys and card numbers, are never stored.")]);
}

function renderNoResults() {
  notice("inline", `No clips match "${state.query}"`, h("p", {}, "Search matches meaning and exact text. Try fewer or different words."));
}

// --- unlock ------------------------------------------------------------------------------------------------

async function unlockNow() {
  setPhase("unlocking");
  try {
    await api("/api/unlock", {});
  } catch (e) {
    if (e.status === 0) return goStopped();
    if (e.status === 410) return goStopped("idle");
    if (e.status === 409) return; // a prompt is already open
    state.error = e.status === 401 ? e.message : "Something went wrong while unlocking. Try again.";
    return setPhase("failed");
  }
  const items = await fetchItems("");
  if (!items) return;
  const animate = !reduced.matches;
  state.items = items;
  state.sel = items.length ? 0 : -1;
  Object.assign(state, { phase: "unlocked", reason: "unlocked" });
  el.main.dataset.phase = "unlocked";
  el.q.disabled = false;
  el.lock.hidden = false;
  renderList();
  renderNotice();
  renderDetail(false);
  refreshState();
  el.q.focus();
  if (!animate) return void (el.bars.hidden = true);
  el.stack.classList.add("revealing");
  el.list.addEventListener("animationend", () => {
    el.stack.classList.remove("revealing");
    el.bars.hidden = true;
  }, { once: true });
}

async function fetchItems(query) {
  const seq = ++state.seq;
  try {
    const { items } = await api(`/api/search?q=${encodeURIComponent(query)}`);
    return seq === state.seq ? items : null;
  } catch (e) {
    handleError(e);
    return null;
  }
}

function handleError(e) {
  if (e.status === 423) setPhase("locked", e.data.reason || "idle");
  else if (e.status === 0) goStopped();
  else if (e.status === 403) notice("over", "This page's session isn't valid", h("p", {}, "Open the link that clipmind ui printed, or run it again."));
  else notice("inline", "Something went wrong", h("p", { class: "err" }, e.message));
}

function goStopped(reason = state.reason) {
  clearInterval(poll);
  const idle = reason === "idle" || Date.now() - state.lastActive >= state.idleMinutes * 60_000;
  setPhase("stopped", idle ? "idle" : "stopped");
}

async function refreshState() {
  try {
    const s = await api("/api/state");
    state.idleMinutes = Math.round(s.idle_seconds / 60) || state.idleMinutes;
    if (s.locked && state.phase === "unlocked") setPhase("locked", s.reason);
    if (s.stopping) goStopped("idle");
    if (!s.locked) {
      setCount(s.count);
      el.held.textContent = s.held_back ? `${s.held_back} held back by the filters` : "";
    }
  } catch (e) {
    if (e.status === 0) goStopped();
  }
}

// --- list and detail ---------------------------------------------------------------------------------------

function rowFor(item, i) {
  const selected = i === state.sel;
  const node = h("li", { class: state.copied === item.id ? "row pulse" : "row", role: "option", id: `r${item.id}`, "aria-selected": String(selected),
    onclick: () => { select(i); }, ondblclick: () => copySelected() });
  if (state.asking === item.id) {
    node.className = "row asking";
    node.append(h("span", { class: "ask" }, "Delete this clip?"), h("span", { class: "ask-actions" },
      h("button", { class: "btn small danger", type: "button", onclick: (e) => { e.stopPropagation(); confirmDelete(); } }, "Delete"),
      h("button", { class: "btn small", type: "button", onclick: (e) => { e.stopPropagation(); askDelete(null); } }, "Keep")));
    return node;
  }
  const when = state.copied === item.id
    ? h("span", { class: "done" }, icon("check"), "Copied") : h("span", { class: "when" }, ago(item.created_ms));
  node.append(h("span", { class: "kind", title: KIND_LABEL[item.kind] }, icon(item.kind)),
    h("span", { class: mono(item.kind) ? "pv mono" : "pv" }, item.preview), when);
  return node;
}

function renderList({ enter = false } = {}) {
  const before = new Map([...el.list.children].map((r) => [r.id, r.getBoundingClientRect()]));
  el.list.replaceChildren(...state.items.map(rowFor));
  flip(before, enter);
  el.q.setAttribute("aria-activedescendant", state.items[state.sel] ? `r${state.items[state.sel].id}` : "");
  el.list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
}

function select(i) {
  if (i < 0 || i >= state.items.length || i === state.sel) return;
  state.sel = i;
  state.asking = null;
  renderList();
  renderDetail();
}

async function renderDetail(swap = true) {
  const item = state.items[state.sel];
  if (state.phase !== "unlocked") {
    return el.detail.replaceChildren(h("div", { class: "detail-bars", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i"), h("i")));
  }
  if (!item) return el.detail.replaceChildren(h("p", { class: "detail-empty" }, state.items.length ? "Select a clip to read it here." : ""));
  let full;
  try {
    full = await api(`/api/item?id=${item.id}`);
  } catch (e) {
    return e.status === 404 ? void 0 : handleError(e);
  }
  if (state.items[state.sel]?.id !== full.id) return;
  const body = h("pre", { class: mono(full.kind) ? "mono" : "" }, full.text);
  const bodyBox = h("div", { class: "detail-body", tabindex: "0", "aria-label": "Clip text" }, body);
  if (full.truncated) {
    bodyBox.append(h("p", { class: "detail-note" },
      `Showing the first ${full.text.length.toLocaleString()} of ${full.chars.toLocaleString()} characters. Copy still copies all of it.`));
  }
  el.detail.className = "detail-pane";
  if (swap && !still()) { void el.detail.offsetWidth; el.detail.classList.add("detail-swap"); }
  el.detail.replaceChildren(
    h("div", { class: "detail-head" }, h("span", { class: "kind" }, icon(full.kind)), KIND_LABEL[full.kind],
      h("span", { class: "sep" }, "/"), h("span", { class: "num" }, `${full.chars.toLocaleString()} characters`),
      h("span", { class: "grow" }), h("span", { class: "num" }, new Date(full.created_ms).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }))),
    bodyBox,
    h("div", { class: "detail-foot" },
      h("button", { class: "btn brass", type: "button", onclick: copySelected }, icon("copy"), "Copy"),
      h("button", { class: "btn quiet danger", type: "button", onclick: () => askDelete(full.id) }, icon("trash"), "Delete")));
}

async function copySelected() {
  const item = state.items[state.sel];
  if (!item) return;
  try {
    await api("/api/copy", { id: item.id });
  } catch (e) {
    return e.status === 404 ? search(state.query) : handleError(e);
  }
  state.copied = item.id;
  el.live.textContent = "Copied to the clipboard";
  clearTimeout(copiedTimer);
  copiedTimer = setTimeout(() => el.list.querySelector(".done")?.classList.add("out"), 1300);
  clearTimeout(copiedTimer2);
  copiedTimer2 = setTimeout(() => { state.copied = null; renderList(); }, 1300 + T_MED);
  renderList();
}

function askDelete(id) {
  state.asking = id;
  renderList();
  if (id !== null) el.live.textContent = "Delete this clip? Press Enter to delete, Escape to keep it.";
}

async function confirmDelete() {
  const id = state.asking;
  state.asking = null;
  try {
    await api("/api/delete", { id });
  } catch (e) {
    return e.status === 404 ? void 0 : handleError(e);
  }
  const at = state.items.findIndex((it) => it.id === id);
  const leaving = document.getElementById(`r${id}`);
  if (leaving && !still()) {
    await leaving.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateX(10px)" }],
      { duration: T_FAST, easing: EASE, fill: "forwards" }).finished.catch(() => {});
  }
  state.items.splice(at, 1);
  state.sel = Math.min(at, state.items.length - 1);
  el.live.textContent = "Clip deleted";
  renderList();
  renderNotice();
  renderDetail();
  refreshState();
}

async function search(query) {
  state.query = query;
  const items = await fetchItems(query);
  if (!items) return;
  const flipEmpty = !items.length !== !state.items.length;
  const apply = () => {
    state.items = items;
    state.sel = items.length ? 0 : -1;
    state.asking = null;
    renderList({ enter: !flipEmpty });
    renderNotice();
    renderDetail();
  };
  flipEmpty ? transition(apply) : apply();
}

// --- input -------------------------------------------------------------------------------------------------

el.q.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => search(el.q.value.trim()), 80);
});
el.lock.addEventListener("click", async () => {
  try { await api("/api/lock", {}); } catch (e) { return handleError(e); }
  transition(() => setPhase("locked", "manual"));
});

document.addEventListener("keydown", (e) => {
  const open = state.phase === "unlocked";
  if (e.key === "/" && open && document.activeElement !== el.q) { e.preventDefault(); el.q.focus(); el.q.select(); return; }
  if (!open) return;
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    select(state.sel + (e.key === "ArrowDown" ? 1 : -1));
  } else if (e.key === "Enter") {
    if (e.target instanceof HTMLButtonElement) return; // a focused button handles its own Enter
    e.preventDefault();
    return state.asking !== null ? confirmDelete() : copySelected();
  } else if (e.key === "Delete" && e.shiftKey && state.items[state.sel]) {
    e.preventDefault();
    askDelete(state.items[state.sel].id);
  } else if (e.key === "Escape") {
    if (state.asking !== null) askDelete(null);
    else if (el.q.value) { el.q.value = ""; search(""); }
    else el.q.blur();
  }
});

let scrollFrame = 0;
el.list.addEventListener("scroll", () => {
  if (scrollFrame) return;
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0;
    document.querySelector(".top").classList.toggle("scrolled", el.list.scrollTop > 8);
  });
}, { passive: true });

// --- start -------------------------------------------------------------------------------------------------

(async function start() {
  setPhase("locked", "start");
  try {
    const s = await api("/api/state");
    state.idleMinutes = Math.round(s.idle_seconds / 60) || state.idleMinutes;
    if (!s.locked) unlockNow(); // reloaded mid-session: the server answers without a new prompt
  } catch (e) {
    return handleError(e);
  }
  poll = setInterval(refreshState, 5000);
})();
