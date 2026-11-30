// Focus mode and physical hover. No state of its own beyond the classes it toggles.

export const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const fine = matchMedia("(hover: hover) and (pointer: fine)");

// --- focus mode: what you're using comes forward ------------------------------------------------------------

let active = [];

export function focusOn(...els) {
  const next = els.filter(Boolean).map((e) => e.closest(".block, .top") || e);
  if (next.length === active.length && next.every((e, i) => e === active[i])) return;
  active.forEach((e) => e.classList.remove("is-active"));
  active = next;
  active.forEach((e) => e.classList.add("is-active"));
  document.body.classList.toggle("focus", active.length > 0);
}

export const clearFocus = () => focusOn();
export const focusActive = () => active.length > 0;
export const insideActive = (node) => active.some((e) => e.contains(node));

// --- physical hover: tilt, sheen, magnetic buttons ----------------------------------------------------------

const TILT = 2; // degrees, at most
const PULL = 3; // px, at most
let frame = 0, pending = null;

function paint() {
  frame = 0;
  const { node, e } = pending;
  const r = node.getBoundingClientRect();
  const x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
  node.style.setProperty("--mx", `${(x * 100).toFixed(1)}%`);
  node.style.setProperty("--my", `${(y * 100).toFixed(1)}%`);
  if (node.classList.contains("btn")) {
    node.style.setProperty("--bx", `${((x - 0.5) * 2 * PULL).toFixed(2)}px`);
    node.style.setProperty("--by", `${((y - 0.5) * 2 * PULL).toFixed(2)}px`);
  } else {
    node.style.setProperty("--ry", `${((x - 0.5) * 2 * TILT).toFixed(2)}deg`);
    node.style.setProperty("--rx", `${((0.5 - y) * 2 * TILT).toFixed(2)}deg`);
  }
}

function reset(node) {
  node.classList.remove("tilt");
  for (const v of ["--mx", "--my", "--bx", "--by", "--rx", "--ry"]) node.style.removeProperty(v);
}

export function initPhysics() {
  const target = (e) => e.target.closest?.(".row:not(.asking), .btn:not(:disabled)");
  document.addEventListener("pointermove", (e) => {
    if (reduced.matches || !fine.matches || e.pointerType !== "mouse") return;
    const node = target(e);
    if (!node || node.closest(".bars")) return;
    node.classList.add("tilt");
    pending = { node, e };
    if (!frame) frame = requestAnimationFrame(paint);
  }, { passive: true });
  document.addEventListener("pointerout", (e) => {
    const node = e.target.closest?.(".row, .btn");
    if (node && !node.contains(e.relatedTarget)) reset(node); // the CSS spring eases it back
  }, { passive: true });
}
