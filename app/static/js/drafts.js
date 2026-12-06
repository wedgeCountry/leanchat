import { state } from "./state.js";

// Composer drafts per session in localStorage (survives reload too); a
// cleared draft is removed as a key so the map does not grow.
const KEY = "leanchat.drafts";

// resolve late: in some environments (node tests, privacy modes) the
// global is only available later or not at all or the access throws
function storage() {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

function readAll() {
  const ls = storage();
  if (!ls) return {};
  try {
    return JSON.parse(ls.getItem(KEY) || "{}") || {};
  } catch {
    return {};
  }
}

function writeAll(map) {
  const ls = storage();
  if (!ls) return;
  try {
    ls.setItem(KEY, JSON.stringify(map));
  } catch {}
}

export function getDraft(sessionId) {
  if (!sessionId) return "";
  return readAll()[sessionId] || "";
}

export function saveDraft(sessionId, text) {
  if (!sessionId) return;
  const map = readAll();
  const t = String(text ?? "");
  if (t) map[sessionId] = t;
  else delete map[sessionId];
  writeAll(map);
}

export function clearDraft(sessionId) {
  if (!sessionId) return;
  const map = readAll();
  if (delete map[sessionId]) writeAll(map);
}

// Loads the draft of the active session into the composer as soon as the active
// session changes (renderAll in main.js calls this on every render; the draft
// of the deselected session is already saved via input event by then).
let syncedId;
export function syncDraftInput() {
  const id = state.activeId ?? null;
  if (id === syncedId) return;
  syncedId = id;
  if (typeof document === "undefined") return;
  const input = document.getElementById("input");
  if (!input) return;
  input.value = getDraft(id);
  input.dispatchEvent(new Event("input")); // Auto-Grow des Composer + Sichern unter der neuen Session
}
