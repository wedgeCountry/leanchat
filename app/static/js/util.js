export const $ = (id) => document.getElementById(id);

// Desktop with mouse/trackpad (hover + fine pointer) vs. touch device
export function isFinePointer() {
  return !!(window.matchMedia && window.matchMedia("(hover:hover) and (pointer:fine)").matches);
}

// true when the scroll container is (almost) at the very bottom - then it is allowed to
// scroll to the end on re-render without yanking the user up while reading.
export function isNearBottom(el, threshold = 80) {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold;
}

// Scroll anchor for re-render: first child that intersects the top edge of the container,
// plus the distance to that edge. After the re-render the
// visible position can be kept exactly, even when heights above the view
// changed (e.g. the streaming bubble above the anchor grows).
export function captureScrollAnchor(el) {
  const top = el.getBoundingClientRect().top;
  for (const child of el.children) {
    const r = child.getBoundingClientRect();
    if (r.bottom > top) return { el: child, offset: r.top - top };
  }
  return null;
}

export function restoreScrollAnchor(el, anchor) {
  if (!anchor || !anchor.el.isConnected) return;
  const top = el.getBoundingClientRect().top;
  const r = anchor.el.getBoundingClientRect();
  el.scrollTop += r.top - top - anchor.offset;
}

export const esc = (s) =>
  String(s ?? "").replace(/[&<>"]/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
  }[c]));

// Insert text at the cursor position (replaces a possible selection).
// Returns new value + new cursor position.
export function spliceAtCursor(value, start, end, text) {
  const v = String(value ?? "");
  const s = Math.max(0, Math.min(start ?? v.length, v.length));
  const e = Math.max(s, Math.min(end ?? s, v.length));
  return { value: v.slice(0, s) + text + v.slice(e), cursor: s + text.length };
}
