// Soft keyboard on mobile devices: without interactive-widget=resizes-content
// (see index.html) only the visual viewport shrinks when the keyboard opens,
// the 100% layout stays at the full layout height - the
// composer gets covered or detaches from the window after a pan of the
// bottom edge. Therefore the root height is coupled to the visual viewport here
// and an existing pan is reset (otherwise the
// composer floats with an empty strip above the keyboard).

export function applyVisualViewport(root, win) {
  const vv = win.visualViewport;
  // scale != 1 ist Pinch-Zoom: Layout-Hoehe nicht anfassen
  if (!vv || vv.scale !== 1) return false;
  root.style.height = `${vv.height}px`;
  win.scrollTo(0, 0);
  return true;
}

export function initViewportSync(win, doc) {
  const root = doc.documentElement;
  const vv = win.visualViewport;
  if (vv) {
    const apply = () => applyVisualViewport(root, win);
    vv.addEventListener("resize", apply);
    vv.addEventListener("scroll", apply);
    apply();
  }
  const input = doc.getElementById("input");
  if (input) input.addEventListener("focus", () => input.scrollIntoView({ block: "nearest" }));
}
