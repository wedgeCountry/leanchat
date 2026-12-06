// Pure logic of the three-level bubble view (unit-testable):
// normal/collapsed additionally clamp the *rendered* lines via CSS line-clamp
// GUI-Zeilen (normal 10, collapsed 1) - unabhaengig von Textzeilenumbruechen;
// clampText only provides the text-based [...] marker.
// Klick-Reihenfolge: normal -> full -> collapsed -> normal.
export const BUBBLE_MODES = ["normal", "full", "collapsed"];
export const NORMAL_MAX_LINES = 10;

export function clampText(text, mode) {
  const t = text || "";
  if (mode === "full") return t;
  const maxLines = mode === "collapsed" ? 1 : NORMAL_MAX_LINES;
  const lines = t.split("\n");
  if (lines.length <= maxLines) return t;
  if (mode === "collapsed") return `${lines[0]} [...]`;
  return `${lines.slice(0, maxLines).join("\n")}\n[...]`;
}

export function isClamped(text, mode) {
  return clampText(text, mode) !== (text || "");
}

export function nextBubbleMode(mode, normalTruncated = true) {
  if (mode === "normal" && !normalTruncated) return "collapsed";
  return BUBBLE_MODES[(BUBBLE_MODES.indexOf(mode) + 1) % BUBBLE_MODES.length];
}

export function bubbleModeTitle(mode) {
  return mode === "normal" ? "Alles anzeigen" : mode === "full" ? "Einklappen" : "Ausklappen";
}

// Invariant: every non-message type (reasoning, toolcall, toolresult) starts collapsed.
export function defaultBubbleMode(type) {
  return type && type !== "message" ? "collapsed" : "normal";
}
