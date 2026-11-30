// A small guided tour: a ring on the real element, an anchored callout, a bottom sheet on phones.
// The steps live in app.js. Dimming and blur come from focus mode (fx.js), not from this file.
import { clearFocus, focusOn, reduced } from "./fx.js";

const GAP = 14;
let steps = [], index = 0, root = null, returnTo = null, onClose = () => {}, frame = 0;

function h(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) k.startsWith("on") ? node.addEventListener(k.slice(2), v) : node.setAttribute(k, v);
  node.append(...kids);
  return node;
}

export const isOpen = () => root !== null;

export function open(list, { start = 0, close = () => {} } = {}) {
  if (root) return;
  steps = list;
  index = start;
  onClose = close;
  returnTo = document.activeElement;
  const dots = h("ol", { class: "tour-dots", "aria-hidden": "true" }, ...steps.map(() => h("li")));
  root = h("div", { class: "tour" },
    h("div", { class: "tour-ring", "aria-hidden": "true" }),
    h("div", { class: "tour-callout", role: "dialog", "aria-modal": "true", "aria-labelledby": "tour-title",
      "aria-describedby": "tour-body", tabindex: "-1" },
    h("h2", { id: "tour-title" }), h("p", { id: "tour-body" }), h("div", { class: "tour-extra" }),
    h("div", { class: "tour-foot" }, dots, h("span", { class: "tour-count" }),
      h("span", { class: "tour-actions" },
        h("button", { class: "btn quiet small", type: "button", "data-act": "skip", onclick: close_ }, "Skip"),
        h("button", { class: "btn small", type: "button", "data-act": "back", onclick: () => go(-1) }, "Back"),
        h("button", { class: "btn brass small", type: "button", "data-act": "next", onclick: () => go(1) }, "Next")))));
  document.body.append(root);
  document.addEventListener("keydown", keys, true);
  addEventListener("resize", queue);
  addEventListener("scroll", queue, { capture: true, passive: true });
  show();
  root.querySelector(".tour-callout").focus();
}

function close_() {
  if (!root) return;
  document.removeEventListener("keydown", keys, true);
  removeEventListener("resize", queue);
  removeEventListener("scroll", queue, { capture: true });
  root.remove();
  root = null;
  clearFocus();
  returnTo?.isConnected && returnTo.focus?.();
  onClose();
}
export { close_ as close };

function go(step) {
  const next = index + step;
  if (next >= steps.length) return close_();
  index = Math.max(0, next);
  show();
}

function keys(e) {
  if (!root) return;
  const onButton = e.target instanceof HTMLButtonElement;
  if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close_(); }
  else if (e.key === "ArrowRight" || (e.key === "Enter" && !onButton)) { e.preventDefault(); e.stopPropagation(); go(1); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); e.stopPropagation(); go(-1); }
  else if (e.key === "Tab") {
    const items = [...root.querySelectorAll("button:not([hidden])")];
    const first = items[0], last = items.at(-1);
    if (e.shiftKey && (e.target === first || e.target === root.querySelector(".tour-callout"))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && e.target === last) { e.preventDefault(); first.focus(); }
  }
}

const visible = (el) => el && el.getClientRects().length > 0;

function show() {
  const step = steps[index];
  let target = step.target?.();
  if (!visible(target)) target = step.fallback?.();
  if (!visible(target)) target = null;
  root.__target = target;
  root.querySelector(".tour-callout").dataset.cat = step.cat || "";
  root.querySelector("#tour-title").textContent = step.title;
  root.querySelector("#tour-body").textContent = step.body;
  const extra = root.querySelector(".tour-extra");
  extra.replaceChildren();
  if (step.action) {
    extra.append(h("button", { class: "btn brass small", type: "button", onclick: async () => { await step.action.run(); go(1); } }, step.action.label));
  }
  if (step.code) extra.append(h("code", {}, step.code));
  root.querySelector(".tour-count").textContent = `${index + 1} of ${steps.length}`;
  root.querySelectorAll(".tour-dots li").forEach((d, i) => d.classList.toggle("on", i === index));
  root.querySelector('[data-act="back"]').hidden = index === 0;
  root.querySelector('[data-act="next"]').textContent = index === steps.length - 1 ? "Done" : "Next";
  root.querySelector('[data-act="skip"]').hidden = index === steps.length - 1;
  if (target) focusOn(target); else clearFocus();
  target?.scrollIntoView({ block: "nearest", behavior: "instant" });
  place();
}

function queue() {
  if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (root) place(); });
}

function place() {
  const callout = root.querySelector(".tour-callout"), ring = root.querySelector(".tour-ring");
  const target = root.__target;
  ring.hidden = !target;
  const sheet = matchMedia("(max-width: 820px)").matches;
  callout.classList.toggle("sheet", sheet);
  if (target) {
    const r = target.getBoundingClientRect(), pad = 6;
    const edge = getComputedStyle(target).borderRadius.split(" ").map((v) => (parseFloat(v) || 0) + pad);
    ring.style.borderRadius = edge.map((v) => `${v}px`).join(" "); // the ring takes the target's shape
    Object.assign(ring.style, { left: `${r.left - pad}px`, top: `${r.top - pad}px`, width: `${r.width + 2 * pad}px`, height: `${r.height + 2 * pad}px` });
  }
  if (sheet) return void Object.assign(callout.style, { left: "", top: "" });
  const w = callout.offsetWidth, hgt = callout.offsetHeight, vw = innerWidth, vh = innerHeight;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  let x = (vw - w) / 2, y = (vh - hgt) / 2;
  if (target) {
    const r = target.getBoundingClientRect();
    const spots = [
      [clamp(r.left, 16, vw - w - 16), r.bottom + GAP], [clamp(r.left, 16, vw - w - 16), r.top - hgt - GAP],
      [r.right + GAP, clamp(r.top, 16, vh - hgt - 16)], [r.left - w - GAP, clamp(r.top, 16, vh - hgt - 16)],
    ];
    const fit = spots.find(([sx, sy]) => sx >= 16 && sy >= 16 && sx + w <= vw - 16 && sy + hgt <= vh - 16);
    // No free side (a target that fills the window): sit inside it, near the lower left, rather than off-screen.
    [x, y] = fit || [clamp(r.left + 24, 16, vw - w - 16), clamp(r.bottom - hgt - 24, 16, vh - hgt - 16)];
  }
  Object.assign(callout.style, { left: `${x}px`, top: `${y}px` });
}
