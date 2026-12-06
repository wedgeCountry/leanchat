import { api, openStream } from "./api.js";
import { activeSession, normalizeMessage, normalizeMessages, state } from "./state.js";
import { $, isNearBottom, captureScrollAnchor, restoreScrollAnchor, isFinePointer } from "./util.js";
import { ICONS } from "./icons.js";
import { bubbleEl, setBubbleMode, setBubbleText, syncBubbleTts, syncBubbleDelete, copyBubbleText } from "./bubbles.js";
import { nextBubbleMode } from "./bubbleMode.js";
import { loadSessions, newSession, changed } from "./sessions.js";
import { clearDraft } from "./drafts.js";
import { uploadPendingAttachments, renderAttachments } from "./attachments.js";
import { confirmModal } from "./confirm.js";
import { resolveSystemPrompt } from "./sessionSettings.js";
import { isBubbleVisible, isDuplicateSystemPrompt, isToolbarMinimal } from "./visibility.js";
import { stopRecording, isSpeaking, stopSpeech } from "./ttsDetectionService.js";

export function setStreamingUI(on) {
  state.streaming = on;
  $("progress").classList.toggle("show", on);
  $("abortBtnSide").classList.toggle("show", on);
  const btn = $("sendBtn");
  btn.classList.toggle("abort", on);
  btn.title = on ? "Abbrechen" : "Senden";
  btn.innerHTML = on ? ICONS.stop : ICONS.send;
}

export function abortStream() {
  const s = activeSession();
  if (s) api.post("/chat/abort", { session_id: s.id }).catch(() => {});
  // Do not close the stream immediately: the done event delivers the final state (open
  // block discarded) and the poll the persisted state — otherwise already
  // persisted blocks briefly drop out of the view until the next poll delivers them.
  pollOnce();
}

// Live data comes exclusively via the service layer: SSE from the in-memory state
// of the MessageService (GET /api/chat/stream/{sid}, versioned state events with seq).
// The poll (GET /api/sessions/{id}) remains the source of truth for the persisted
// state and overwrites the SSE state as soon as the generation ends and a poll has
// freshly read the persisted state (generating=0 + successful detail fetch).
let sseState = null; // { seq, messages, sid } — letzter Stand aus der Service-Layer
let liveStream = null;
let lastSseAt = 0; // letzter Empfang eines SSE-Events (state/chunk/ping) für den Watchdog
// Watchdog threshold: > 3x server-side heartbeat (default 15s). A silently
// dead connection (proxy/NAT timeout without error event) is closed and
// reopened on the same poll tick (full state on connect via seq merge).
const SSE_WATCHDOG_MS = 45_000;

// Pure merge (testable): adopt state event (full snapshot), apply chunk event (only new
// fragments) to the live bubble; only if seq is newer.
export function applySseState(ev, cur) {
  if (!ev || typeof ev.seq !== "number") return cur;
  if (cur && ev.seq <= cur.seq) return cur;
  if (ev.type === "state") {
    const messages = normalizeMessages(ev.messages || []).map((m) =>
      m.id == null && !m.ts ? { ...m, ts: Date.now() } : m // Live-Messages (ts=0) ans Ende sortieren
    );
    return { seq: ev.seq, messages };
  }
  if (ev.type === "chunk") {
    const base = cur ? [...cur.messages] : normalizeMessages(state.messages || []);
    for (const c of ev.chunks || []) applyChunk(base, c);
    return { seq: ev.seq, messages: base };
  }
  if (ev.type === "finalized") {
    // Completed blocks arrive in stream order -> map them onto the live bubbles
    // (id=null) in the same order and tag them with id/ts
    const base = cur ? [...cur.messages] : normalizeMessages(state.messages || []);
    const liveIdxs = [];
    base.forEach((m, i) => { if (m.id == null) liveIdxs.push(i); });
    for (const [i, b] of (ev.blocks || []).entries()) {
      const idx = liveIdxs[i];
      if (idx == null) break;
      if (base[idx].type === b.kind) base[idx] = { ...base[idx], id: b.id, ts: b.ts };
    }
    return { seq: ev.seq, messages: base };
  }
  return cur;
}

// Apply a stream fragment: append to the open live bubble, new bubble on
// new_block/type change. Tool blocks arrive as full text (append=false, rendered server-side).
export function applyChunk(messages, c) {
  const live = messages.length ? messages[messages.length - 1] : null;
  if (!c.new_block && live && live.id == null && live.type === c.kind) {
    live.text = c.append ? live.text + c.text : c.text;
    return;
  }
  messages.push(
    normalizeMessage({ id: null, role: "assistant", type: c.kind, text: c.text || "", in_context: c.kind !== "reasoning", ts: Date.now() })
  );
}

// The view follows the SSE state as long as one exists for the active session — even briefly
// after stream end, when the last polled state is still the older one; otherwise the
// finished streamed bubble would disappear until the next poll delivers it (flicker +
// scroll jump). An SSE state of another session is ignored.
export function pickViewMessages(sse, messages, activeId) {
  return sse && sse.sid === activeId ? sse.messages : messages;
}

function viewMessages() {
  return pickViewMessages(sseState, state.messages, activeSession()?.id ?? null);
}

// Additionally applies a list mutation to the live SSE state (only if it belongs to the
// active session). Without the mirroring, the next view would show the old state
// and a locally deleted/changed bubble would briefly reappear until the
// next SSE event (seq+1) arrives from the server.
export function applyToLiveState(sse, activeId, mutate) {
  if (!sse || sse.sid !== activeId) return sse;
  return { ...sse, messages: mutate(sse.messages) };
}

function liveId() {
  return activeSession()?.id ?? null;
}

function closeStreamSocket() {
  if (liveStream) {
    liveStream.close();
    liveStream = null;
  }
}

export function closeLiveStream() {
  closeStreamSocket();
  if (sseState) {
    sseState = null;
    renderChat(viewMessages());
  }
}

function openLiveStream(s) {
  closeStreamSocket(); // sseState bleibt: nahtloser Uebergang beim (Re-)Connect per seq-Merge
  liveStream = openStream(`/chat/stream/${s.id}`);
  lastSseAt = Date.now(); // frischer Connect: Watchdog zaehlt ab jetzt
  liveStream.onmessage = (e) => {
    let ev;
    try {
      ev = JSON.parse(e.data);
    } catch {
      return;
    }
    lastSseAt = Date.now();
    if (ev.type === "ping") return; // Heartbeat: nur Liveness, kein State-Change
    if (ev.type === "state" || ev.type === "chunk" || ev.type === "finalized") {
      const merged = applySseState(ev, sseState);
      if (merged !== sseState) {
        sseState = { ...merged, sid: s.id };
        renderChat(viewMessages());
      }
    } else if (ev.type === "done" || ev.type === "idle" || ev.type === "error") {
      // Only close the socket, sseState stays as the view: the next poll
      // (generating=0 + fresh fetch) replaces it with the persisted state.
      closeStreamSocket();
      pollOnce();
    }
  };
  liveStream.onerror = () => closeLiveStream();
}

// Primarily chronological by ts (ms; each stream block carries its completion
// timestamp as ts on type change in the LLM stream). On equal ts the turn order counts
// (each user message opens a new turn); within a turn the final assistant message lands
// after its special types, toolcall before toolresult.
const _TYPE_TIE_RANK = { reasoning: 0, toolcall: 1, toolresult: 2 };

export function sortMessagesForRender(messages) {
  const byTsId = [...messages].sort((a, b) => {
    const d = (a.ts ?? 0) - (b.ts ?? 0);
    return d !== 0 ? d : (a.id ?? 0) - (b.id ?? 0);
  });
  const turnOf = new Map();
  let turn = 0;
  for (const m of byTsId) {
    if (m.role === "user" && m.type === "message") turn += 1;
    turnOf.set(m, turn);
  }
  return byTsId.sort((a, b) => {
    const d = (a.ts ?? 0) - (b.ts ?? 0);
    if (d !== 0) return d;
    const t = turnOf.get(a) - turnOf.get(b);
    if (t !== 0) return t;
    const fa = a.type === "message" && a.role === "assistant" ? 1 : 0;
    const fb = b.type === "message" && b.role === "assistant" ? 1 : 0;
    if (fa !== fb) return fa - fb;
    const ra = _TYPE_TIE_RANK[a.type] ?? 0;
    const rb = _TYPE_TIE_RANK[b.type] ?? 0;
    if (ra !== rb) return ra - rb;
    return (a.id ?? 0) - (b.id ?? 0);
  });
}

export function findLastUserMessage(messages) {
  const sorted = sortMessagesForRender(messages || []);
  for (let i = sorted.length - 1; i >= 0; i--) {
    if (sorted[i].role === "user" && sorted[i].type === "message") return sorted[i];
  }
  return null;
}

export function hasMessagesAfter(messages, id) {
  const sorted = sortMessagesForRender(messages || []);
  const idx = sorted.findIndex((x) => x.id === id);
  return idx >= 0 && sorted.slice(idx + 1).length > 0;
}

let lastMessages = [];

// Local adoption of a successful mutation (keyed by id; ids are AUTOINCREMENT-
// monotonic per session). The next poll/fetch or the next SSE event overwrites
// with the server-side state. The mutation is also mirrored onto the live SSE state,
// so that the view does not briefly show the old state during the generation.
export function applyLocalMessage(m) {
  const n = normalizeMessage(m);
  const upsert = (list) => {
    const i = list.findIndex((x) => x.id === n.id);
    if (i < 0) return [...list, n];
    const copy = list.slice();
    copy[i] = n;
    return copy;
  };
  state.messages = upsert(state.messages);
  sseState = applyToLiveState(sseState, liveId(), upsert);
  return n;
}

// Update the optimistic live message (id=null) in-place with the server-side response
// : the same object lives in state.messages and sseState, so mutating is enough -
// the bubble stays in renderChat thanks to the reference comparison.
export function assignLocalMessageId(m, serverMsg) {
  Object.assign(m, normalizeMessage(serverMsg));
  return m;
}

// Optimistische Live-Message (id=null) per Referenz entfernen - removeLocalMessage(null)
// would hit all live messages
function dropLocalMessage(m) {
  const drop = (list) => list.filter((x) => x !== m);
  state.messages = drop(state.messages);
  sseState = applyToLiveState(sseState, liveId(), drop);
}

export function removeLocalMessage(mid) {
  state.messages = state.messages.filter((x) => x.id !== mid);
  sseState = applyToLiveState(sseState, liveId(), (msgs) => msgs.filter((x) => x.id !== mid));
}

export function removeLocalMessagesAfter(mid) {
  // id > mid is exactly the set deleted server-side (q_delete_messages_after);
  // Live-Messages (id=null) bleiben erhalten (null <= mid)
  const keep = (msgs) => msgs.filter((x) => x.id <= mid);
  state.messages = keep(state.messages);
  sseState = applyToLiveState(sseState, liveId(), keep);
}

// Keyed reconciliation: bubbles are reused per message and only updated
// on change, instead of rebuilding the whole chat DOM on every poll.
const bubbleNodes = new Map();
let bubbleNodesSid = null;

function bubbleKey(m, idx) {
  if (m.id != null) return `msg-${m.id}`;
  return m.role === "system" ? "sys-prompt" : `live-${idx}`;
}

// Stream end/type change: the open block (id=null, key live-<idx>) is persisted
// (key msg-<id>) and its bubble is rebuilt for that. Without the adoption, the
// expand mode chosen by the user falls back to defaultBubbleMode. There is at most one
// live block, so comparing role+type suffices (testable, nodes as parameters).
export function inheritedBubbleMode(nodes, m) {
  if (!m) return undefined;
  for (const [key, el] of nodes) {
    if (!key.startsWith("live-")) continue;
    const lm = el._msg;
    if (lm && lm.id == null && lm.role === m.role && lm.type === m.type) return el.dataset.mode;
  }
  return undefined;
}

function updateBubble(b, m, showResend, showEdit) {
  b._msg = m;
  const text = m.text || "";
  if (b._fullText !== text) setBubbleText(b, text);
  const inCtx = m.inContext !== false;
  const chk = b.querySelector(".chk");
  if (chk) chk.checked = inCtx;
  if (m.type !== "reasoning") {
    b.classList.toggle("selected", inCtx);
    b.classList.toggle("deselected", !inCtx);
  }
  const resend = b.querySelector(".resendBtn");
  if (resend) resend.classList.toggle("u-hidden", !showResend);
  const edit = b.querySelector(".editBtn");
  if (edit) edit.classList.toggle("u-hidden", !showEdit);
  syncBubbleDelete(b);
  syncBubbleTts(b);
}

// Re-apply the current speech availability to all rendered bubbles
export function syncAllBubbleTts() {
  for (const b of bubbleNodes.values()) syncBubbleTts(b);
}

export function scrollChatToBottom() {
  const chat = $("chat");
  chat.scrollTop = chat.scrollHeight;
}

export function renderChat(messages) {
  const chat = $("chat");
  const s = activeSession();
  // Keys are assigned per session (msg-<id> starts at 1 per session): bubbles of the
  // old session must not be reused after a switch - not even their expand mode.
  // Out of the map clear alone the DOM nodes do not disappear.
  if (bubbleNodesSid !== (s?.id ?? null)) {
    for (const el of bubbleNodes.values()) el.remove();
    bubbleNodes.clear();
    bubbleNodesSid = s?.id ?? null;
  }
  if (!s || !messages?.length) {
    lastMessages = [];
    cancelEdit();
    // Only remove bubbles; the session settings button stays as first child of #chat
    for (const el of [...chat.children]) if (el.id !== "sessionSettingsBtn") el.remove();
    bubbleNodes.clear();
    const empty = document.createElement("div");
    empty.dataset.testid = "chat-empty";
    empty.className = "chatEmpty";
    empty.textContent = s ? "Neue Session – schreibe die erste Nachricht." : "Erstelle eine neue Session, um zu starten.";
    chat.appendChild(empty);
    return;
  }
  chat.querySelector('[data-testid="chat-empty"]')?.remove();
  // only scroll to the end if the user is already at the bottom (refresh/poll
  // must not interrupt reading scrolled up); otherwise keep the visible
  // position exactly via an anchor, even if bubbles above the
  // view grow or are added via the stream
  const pinToBottom = isNearBottom(chat);
  const anchor = pinToBottom ? null : captureScrollAnchor(chat);
  const sortedMessages = sortMessagesForRender(messages);
  lastMessages = sortedMessages;
  if (editingMessageId != null && !sortedMessages.some((m) => m.id === editingMessageId)) cancelEdit();
  const lastUser = findLastUserMessage(sortedMessages);
  const items = [];
  const sysPrompt = resolveSystemPrompt(state.settings, state.sessionSettings);
  const sysShown = !!(sysPrompt && sysPrompt.trim() && state.settings.show_system_prompt !== false);
  if (sysShown) {
    items.push({ m: { role: "system", type: "message", text: sysPrompt, in_context: true }, showResend: false, showEdit: false });
  }
  for (const m of sortedMessages.filter((m) => isBubbleVisible(m, state.settings))) {
    // do not render the session system message twice when identical to the settings prompt
    if (sysShown && isDuplicateSystemPrompt(m, sysPrompt)) continue;
    items.push({ m, showResend: m === lastUser, showEdit: m === lastUser });
  }
  const seen = new Set();
  for (const [idx, item] of items.entries()) {
    const key = bubbleKey(item.m, idx);
    seen.add(key);
    let b = bubbleNodes.get(key);
    if (!b && item.m.id != null) {
      // The message had key live-<idx> as a live bubble (id=null); after
      // persisting the key is msg-<id>. Via reference comparison (same object)
      // the existing bubble is adopted instead of rebuilt (no flicker).
      for (const [liveKey, el] of bubbleNodes) {
        if (liveKey.startsWith("live-") && el._msg === item.m) {
          bubbleNodes.delete(liveKey);
          bubbleNodes.set(key, el);
          b = el;
          break;
        }
      }
    }
    if (!b) {
      b = bubbleEl(item.m, handlers, {
        showResend: item.showResend,
        showEdit: item.showEdit,
        mode: inheritedBubbleMode(bubbleNodes, item.m),
      });
      bubbleNodes.set(key, b);
    } else {
      updateBubble(b, item.m, item.showResend, item.showEdit);
    }
    chat.appendChild(b); // appendChild verschiebt bestehende Knoten an die richtige Stelle
  }
  for (const [key, el] of bubbleNodes) {
    if (!seen.has(key)) {
      el.remove();
      bubbleNodes.delete(key);
    }
  }
  if (pinToBottom) chat.scrollTop = chat.scrollHeight;
  else restoreScrollAnchor(chat, anchor);
}

// Renders the current view (SSE live state of the active session, otherwise poll state) —
// refreshChat in main.js uses this so that a changed() during the generation does not
// throw the open live block out of the view.
export function renderChatView() {
  renderChat(viewMessages());
}

// Minimalism: context menu depending on device — desktop (fine pointer): RIGHT-CLICK
// (contextmenu) overwrites the system menu and opens the app menu; click/double-click
// open nothing there. Touch (no hover): DOUBLE-tap opens the app menu, long press stays
// native (system menu + text selection — web pages cannot append entries to the system menu).
// A single tap on touch additionally cycles the bubble's expand mode
// (normal -> full -> collapsed -> normal), like the chevron in normal mode (see onBubbleTap).
// If a playback (TTS) is running, in minimalism a double-tap/double-click on a
// bubble or the Esc key stops the playback (see onBubbleTap / initBubbleMenu).
let ctxMenu = null;
let ctxMenuDocHandler = null;

export function closeBubbleCtxMenu() {
  if (ctxMenuDocHandler) {
    document.removeEventListener("pointerdown", ctxMenuDocHandler);
    ctxMenuDocHandler = null;
  }
  if (ctxMenu) {
    ctxMenu.remove();
    ctxMenu = null;
  }
}

function openBubbleCtxMenu(b, x, y) {
  closeBubbleCtxMenu();
  const menu = document.createElement("div");
  menu.className = "ctxMenu";
  menu.dataset.testid = "bubble-context-menu";
  // Menu with text only (no icons)
  const addItem = (testid, label, fn) => {
    const item = document.createElement("button");
    item.dataset.testid = testid;
    item.textContent = label;
    item.onclick = () => {
      closeBubbleCtxMenu();
      fn();
    };
    menu.appendChild(item);
  };
  // always on top: text actions of the bubble
  addItem("ctx-copy", "Kopieren", () => copyBubbleText(b));
  // then the actions of the (hidden) toolbar — copy is already on top as ctx-copy
  for (const ctl of b.querySelectorAll(".bubbleHead .iconBtn, .bubbleHead .chk")) {
    if (ctl.classList.contains("copyBtn")) continue;
    if (ctl.classList.contains("chk")) {
      // context checkbox as a toggle with a state-dependent label
      const inCtx = b._msg?.inContext !== false;
      addItem("ctx-toggle-context", inCtx ? "Aus dem Kontext ausschließen" : "In den Kontext einschließen", () => ctl.click());
      continue;
    }
    addItem(`ctx-${ctl.dataset.testid || "action"}`, ctl.title || "Aktion", () => ctl.click());
  }
  if (!menu.children.length) return;
  menu.style.left = "0px";
  menu.style.top = "0px";
  document.body.appendChild(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x || 8, window.innerWidth - r.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(y || 8, window.innerHeight - r.height - 8))}px`;
  ctxMenu = menu;
  ctxMenuDocHandler = (ev) => {
    // tap outside the menu and outside bubbles closes it immediately;
    // taps on bubbles are treated as toggles in the click handler (onBubbleTap)
    if (ctxMenu && !ctxMenu.contains(ev.target) && !ev.target.closest?.(".bubble")) closeBubbleCtxMenu();
  };
  document.addEventListener("pointerdown", ctxMenuDocHandler);
  document.addEventListener("keydown", (ev) => ev.key === "Escape" && closeBubbleCtxMenu(), { once: true });
}

// Only a short tap without movement counts — not scrolling/panning with the finger. The menu
// only opens on DOUBLE-tap; the single tap cycles the bubble's expand mode instead
// (like the chevron, see bubbles.js). If a playback is running, the
// DOUBLE-tap stops the playback instead (then no menu, no expand change).
// If a text selection was active at pointerdown
// (system selection menu open), the tap opens no menu: it cancels the
// selection (hadSelection is measured at pointerdown because the browser may already
// collapse the selection at pointerdown).
let tapStart = null; // { x, y, t, hadSelection } des pointerdown auf einer Bubble
let lastTap = null; // { t, x, y, bubble } des letzten kurzen Taps (Doppel-Tap-Erkennung)
let pendingModeTap = null; // { timer, bubble } — Einfach-Tap-Expand, wartet das Doppel-Tap-Fenster ab
const TAP_MAX_MOVE_PX = 10;
const TAP_MAX_MS = 500;
const DBL_TAP_MAX_MS = 350;
const DBL_TAP_MAX_PX = 30;

function cancelPendingModeTap() {
  if (pendingModeTap) {
    clearTimeout(pendingModeTap.timer);
    pendingModeTap = null;
  }
}

export function onBubbleTap(e) {
  if (!isToolbarMinimal(state.settings)) return; // ohne Minimalismus normales Klick-Verhalten
  if (e.target.closest("button, input, textarea, a")) return; // interaktive Elemente unveraendert
  const b = e.target.closest?.(".bubble");
  if (!b) return;
  if (isFinePointer()) {
    // Desktop: click/double-click never open the menu (that comes from right-click/contextmenu);
    // a click with the menu open closes it again. lastTap is still tracked so that the
    // second pointerdown of the double-click can suppress the word selection (Firefox).
    if (ctxMenu) {
      closeBubbleCtxMenu();
      lastTap = null;
      return;
    }
    const dbl =
      lastTap &&
      e.timeStamp - lastTap.t <= DBL_TAP_MAX_MS &&
      Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) <= DBL_TAP_MAX_PX &&
      lastTap.bubble === b;
    lastTap = { t: e.timeStamp, x: e.clientX, y: e.clientY, bubble: b };
    if (dbl && isSpeaking()) stopSpeech(); // Doppelklick stoppt die Wiedergabe; einzelner Klick nicht
    return;
  }
  const start = tapStart;
  tapStart = null;
  if (!start || Math.hypot(e.clientX - start.x, e.clientY - start.y) > TAP_MAX_MOVE_PX || e.timeStamp - start.t > TAP_MAX_MS) return; // kein kurzer Tap (z. B. Scroll-Geste)
  if (start.hadSelection) {
    lastTap = null; // System-Auswahlmenue war offen -> Tap bricht Auswahl ab, zaehlt nicht als Tap
    return;
  }
  if (ctxMenu) {
    cancelPendingModeTap();
    closeBubbleCtxMenu(); // Tap bei offenem Menue schliesst alle Kontextmenues
    lastTap = null;
    return;
  }
  const dbl =
    lastTap &&
    e.timeStamp - lastTap.t <= DBL_TAP_MAX_MS &&
    Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) <= DBL_TAP_MAX_PX &&
    lastTap.bubble === b;
  lastTap = { t: e.timeStamp, x: e.clientX, y: e.clientY, bubble: b };
  if (dbl) {
    lastTap = null;
    cancelPendingModeTap(); // Doppel-Tap ist eine eigene Aktion: aendert nicht den Expand-Modus
    if (isSpeaking()) stopSpeech(); // Doppel-Tap waehrend Wiedergabe: stoppen statt Menue oeffnen
    else openBubbleCtxMenu(b, e.clientX, e.clientY);
    return;
  }
  // Einfacher Tap: Expand-Modus zyklisch weiterschalten (normal -> full -> collapsed -> normal).
  // Delayed by the double-tap window so that a double-tap does not additionally change the mode;
  // scroll gestures never arrive here (movement/time see above) and stay untouched.
  cancelPendingModeTap();
  pendingModeTap = {
    bubble: b,
    timer: setTimeout(() => {
      pendingModeTap = null;
      setBubbleMode(b, nextBubbleMode(b.dataset.mode || "normal", b._normalTruncated));
    }, DBL_TAP_MAX_MS),
  };
}

// Desktop: right-click on a bubble overwrites the system context menu with the app menu
export function onBubbleContextMenu(e) {
  if (!isToolbarMinimal(state.settings)) return;
  if (!isFinePointer()) return; // Touch: Langdruck bleibt nativ (Systemmenue + Textauswahl)
  const b = e.target.closest?.(".bubble");
  if (!b) return;
  e.preventDefault();
  openBubbleCtxMenu(b, e.clientX, e.clientY);
}

export function initBubbleMenu() {
  const chat = $("chat");
  chat.addEventListener("click", onBubbleTap); // Touch: Einfach-Tap = Expand-Zyklus, Doppel-Tap-Menue (Desktop: nur Schliessen)
  chat.addEventListener("contextmenu", onBubbleContextMenu); // Desktop: Rechtsklick-Menue (Touch: nativ)
  chat.addEventListener("pointerdown", (e) => {
    const b = e.target.closest?.(".bubble");
    if (!b) {
      tapStart = null;
      return;
    }
    // Double-tap on the same bubble: second pointerdown canceln — that is the system default
    // that selects the word under the tap in Firefox. click/dblclick still fire (pointer events spec)
    if (
      isToolbarMinimal(state.settings) &&
      lastTap &&
      e.timeStamp - lastTap.t <= DBL_TAP_MAX_MS &&
      Math.hypot(e.clientX - lastTap.x, e.clientY - lastTap.y) <= DBL_TAP_MAX_PX &&
      lastTap.bubble === b
    ) {
      e.preventDefault();
    }
    const sel = window.getSelection();
    tapStart = { x: e.clientX, y: e.clientY, t: e.timeStamp, hadSelection: !!(sel && !sel.isCollapsed) };
  });
  chat.addEventListener("dblclick", (e) => {
    // Desktop: Doppelklick-Wortauswahl im Minimalismus zusaetzlich unterdruecken
    if (isToolbarMinimal(state.settings) && e.target.closest?.(".bubble")) e.preventDefault();
  });
  chat.addEventListener("scroll", () => closeBubbleCtxMenu(), { passive: true });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && isSpeaking()) stopSpeech(); // Esc stoppt die laufende Wiedergabe
  });
}

// Select-all within a bubble (Ctrl/Cmd+A or system menu "Select all") selects
// only the bubble text, not the whole app; normal text selection (drag/long press) stays native.
let lastBubble = null; // zuletzt per pointerdown beruehrte Bubble (Fallback ohne aktive Auswahl)

function bubbleBodyForSelectAll() {
  const sel = window.getSelection();
  const node = sel && sel.anchorNode;
  const el = node ? (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement) : null;
  const body = el && el.closest ? el.closest(".bubble .bubbleBody") : null;
  return body || (lastBubble ? lastBubble.querySelector(".bubbleBody") : null);
}

function isFieldActive() {
  const ae = document.activeElement;
  return !!(ae && (ae.tagName === "INPUT" || ae.tagName === "TEXTAREA" || ae.tagName === "SELECT" || ae.isContentEditable)); // Composer/Overlays: natives Select-All des Feldes
}

function selectBubbleBody(body) {
  const range = document.createRange();
  range.selectNodeContents(body);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

// The native "Select all" (Android system menu/webview) does not reliably fire a
// cancellable selectall event, but directly sets a document-wide selection that lands in
// selectionchange - therefore the restriction to the bubble also applies there.
function isWholeDocumentSelection(sel) {
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  const docRange = document.createRange();
  docRange.selectNodeContents(document.documentElement);
  const r = sel.getRangeAt(0);
  return r.compareBoundaryPoints(Range.START_TO_START, docRange) <= 0 && r.compareBoundaryPoints(Range.END_TO_END, docRange) >= 0;
}

export function initBubbleSelectAll() {
  document.addEventListener("pointerdown", (e) => {
    lastBubble = e.target.closest?.(".bubble") || null;
  }, true);
  const scopeToBubble = (e) => {
    if (isFieldActive()) return;
    const body = bubbleBodyForSelectAll();
    if (!body) return;
    e.preventDefault();
    selectBubbleBody(body);
  };
  document.addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() === "a" && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey) scopeToBubble(e);
  });
  document.addEventListener("selectall", scopeToBubble, true); // "Alles auswaehlen" aus dem System-Auswahlmenue (mobil), soweit das Event feuert
  document.addEventListener("selectionchange", () => {
    if (isFieldActive()) return;
    const sel = window.getSelection();
    if (!isWholeDocumentSelection(sel)) return; // normale Textauswahl (Ziehen/Langdruck) bleibt unangetastet
    const body = bubbleBodyForSelectAll();
    if (body) selectBubbleBody(body);
  });
}

// Edit mode: id of the user message currently being edited in the edit overlay
let editingMessageId = null;

export function cancelEdit() {
  if (editingMessageId == null) return;
  editingMessageId = null;
  $("editOverlay").classList.remove("open");
}

// Edit overlay: modal in bubble style with textarea and send/abort buttons
function openEditOverlay(m) {
  const ta = $("editInput");
  ta.value = m.text || "";
  $("editOverlay").classList.add("open");
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
}

export function initEditOverlay() {
  const overlay = $("editOverlay");
  const ta = $("editInput");
  $("editSendBtn").onclick = () => {
    if (editingMessageId != null) void submitEdit(editingMessageId, ta.value);
  };
  $("editCancelBtn").onclick = () => cancelEdit();
  overlay.addEventListener("click", (e) => {
    if (e.target === overlay) cancelEdit();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("open")) cancelEdit();
  });
  ta.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Escape") {
      e.preventDefault();
      cancelEdit();
    } else if (e.key === "Enter" && !e.shiftKey) {
      // Enter always sends (Shift+Enter = line break)
      e.preventDefault();
      if (editingMessageId != null) void submitEdit(editingMessageId, ta.value);
    }
  });
}

// Edit and resend share this path: patch, delete everything after that
async function resubmitMessage(s, mid, text, attachments) {
  const updated = await api.patch(`/sessions/${s.id}/messages/${mid}`, { text, attachments });
  applyLocalMessage(updated);
  try {
    await api.del(`/sessions/${s.id}/messages/after/${mid}`);
    removeLocalMessagesAfter(mid);
  } catch {}
}

async function resendMessage(m) {
  const s = activeSession();
  if (!s || state.streaming || s.generating || m.id == null) return;
  await resubmitMessage(s, m.id, m.text || "", m.attachments || []);
  await loadSessions();
  changed();
  await triggerGeneration(s);
}

// Trigger generation after send/edit (server-side background task).
async function triggerGeneration(s) {
  renderChat(viewMessages()); // lokal gepflegte History (send/resubmit) direkt rendern
  scrollChatToBottom(); // nach dem Absenden direkt zur neuen Nachricht/Antwort springen
  try {
    // The server builds the chat history from the session DB (valid LLM format incl. tool calls);
    // model/connection come server-side from the session/default tile
    await api.post("/chat", { session_id: s.id });
  } catch (err) {
    if (err.status === 409) {
      // A generation is already running (e.g. double POST): do not persist an error,
      // but attach to the running stream
      setStreamingUI(true);
      openLiveStream(s);
      await pollOnce();
      ensurePolling();
      return;
    }
    const em = { role: "system", type: "message", text: "Fehler: " + err.message, in_context: false };
    const stored = await api.post(`/sessions/${s.id}/messages`, em).catch(() => null);
    if (stored) applyLocalMessage(stored);
    await loadSessions();
    changed();
    return;
  }
  setStreamingUI(true);
  openLiveStream(s); // Live-Chunks direkt aus der Service-Layer (In-Memory)
  await pollOnce();
  ensurePolling();
}

// Submit from the edit overlay (send button or Enter)
async function submitEdit(mid, rawText) {
  const s = activeSession();
  if (!s || state.streaming || s.generating || editingMessageId !== mid) return;
  const text = (rawText || "").trim();
  if (!text) {
    cancelEdit();
    return;
  }
  const detail = await api.get(`/sessions/${s.id}`);
  const old = normalizeMessages(detail.messages).find((x) => x.id === mid);
  await resubmitMessage(s, mid, text, old?.attachments || []);
  cancelEdit();
  await loadSessions();
  changed();
  await triggerGeneration(s);
}

const handlers = {
  onEdit: (m) => {
    if (state.streaming || !m || m.id == null || editingMessageId === m.id) return;
    cancelEdit();
    editingMessageId = m.id;
    openEditOverlay(m);
  },
  onToggleContext: (m) => {
    const s = activeSession();
    if (m.id != null && s)
      api
        .patch(`/sessions/${s.id}/messages/${m.id}`, { in_context: m.inContext })
        .then((updated) => applyLocalMessage(updated))
        .catch(() => {});
  },
  onDelete: async (m) => {
    const ok = await confirmModal({ title: "Nachricht löschen", text: "Diese Nachricht löschen?" });
    if (!ok) return;
    const s = activeSession();
    if (m.id != null && s) {
      try {
        await api.del(`/sessions/${s.id}/messages/${m.id}`);
        removeLocalMessage(m.id);
      } catch {}
    }
    changed();
  },
  onResend: (m) => {
    void resendMessage(m);
  },
};

// Polling the server-side generation state: the LLM generation runs
// server-side in a background task and is persisted into the session.
// Nothing is lost when the app goes to the background.
const POLL_MS = 1200;
let pollTimer = null;
let pollInFlight = false;

// Manifest sync: the manifest carries only (id, ts, generating) per message - only messages
// with diverging ts are fetched individually; after that the client state is current.
export async function syncFromManifest(sid, man) {
  const prevById = new Map(state.messages.filter((m) => m.id != null).map((m) => [m.id, m]));
  const next = [];
  for (const meta of man.messages || []) {
    if (meta.generating || meta.id == null) continue; // Live-Block kommt per SSE-Chunk bzw. Poll
    const cur = prevById.get(meta.id);
    if (cur && (cur.ts ?? 0) === meta.ts) next.push(cur);
    else next.push(normalizeMessage(await api.get(`/sessions/${sid}/messages/${meta.id}`)));
  }
  state.messages = next;
  state.messagesSid = sid;
}

export async function pollOnce() {
  if (pollInFlight) return;
  pollInFlight = true;
  try {
    await loadSessions().catch(() => {});
    const s = activeSession();
    const generating = !!s?.generating;
    // Watchdog: no SSE event for too long -> connection silently dead; socket
    // close (sseState stays for the seq merge on reconnect), the poll
    // reopens right away and falls back to /messages/generating if needed
    if (liveStream && Date.now() - lastSseAt > SSE_WATCHDOG_MS) closeStreamSocket();
    if (generating && s && !liveStream) openLiveStream(s);
    let synced = false;
    if (s) {
      try {
        if (state.messagesSid !== s.id || state.messages.length === 0) {
          // Full state only on session switch/first load - never in the poll loop
          const detail = await api.get(`/sessions/${s.id}`);
          state.messages = normalizeMessages(detail.messages);
          state.messagesSid = s.id;
        } else {
          await syncFromManifest(s.id, await api.get(`/sessions/${s.id}/manifest`));
        }
        synced = true;
      } catch {}
    }
    // Without an open SSE stream (e.g. connection drop): chunks of the generating
    // message are polled directly (replace on the live bubble)
    if (generating && s && !liveStream) {
      try {
        const live = await api.get(`/sessions/${s.id}/messages/generating`);
        const merged = applySseState(
          { type: "chunk", seq: live.seq, chunks: [{ kind: live.message.type, text: live.message.text, append: false, new_block: false }] },
          sseState
        );
        if (merged !== sseState) sseState = { ...merged, sid: s.id };
      } catch {}
    }
    setStreamingUI(generating);
    if (!generating) {
      closeStreamSocket();
      // Discard the SSE state only when the poll has freshly read the persisted state
      // — otherwise the view falls back to the older poll state after stream end
      if (synced) sseState = null;
    }
    const view = viewMessages();
    if (JSON.stringify(view) !== JSON.stringify(lastMessages)) renderChat(view);
    // Poll loop as long as the *open* session is generating or the last sync failed
    // (otherwise a stale SSE state would remain at generating 1->0 until refresh) -
    // a background generation must not force an idle tab into permanent polling
    if (s?.generating || (s && !synced)) ensurePolling();
    else stopPolling();
  } finally {
    pollInFlight = false;
  }
}

export function ensurePolling() {
  if (!pollTimer) pollTimer = setInterval(pollOnce, POLL_MS);
}

export function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

// In-flight guard for send(): streaming/generating are only set at the end of send()
// and the chat line is only cleared after the first awaits - a second
// call in the same window (double-tap on send, Enter right after the browser's
// dictation plus tap) must not POST the same message again.
let sending = false;

export async function send() {
  // server-side running generating (e.g. after reload) also shows abort instead of send
  if (state.streaming || activeSession()?.generating) {
    abortStream();
    return;
  }
  if (sending) return;
  sending = true;
  try {
    stopRecording({ discard: true });
    const input = $("input");
    const text = input.value.trim();
    if (!text && !state.pendingAttachments.length) return;
    // Optimistic: clear the composer immediately and render the own message as a live message
    // (id=null), instead of waiting for upload/persist/POST /chat; on error
    // Rollback (siehe catch unten)
    const pending = state.pendingAttachments.splice(0);
    input.value = "";
    input.style.height = "auto";
    input.style.overflowY = "hidden";
    renderAttachments();
    let optimistic = null;
    try {
      let s = activeSession();
      if (!s) {
        await newSession(true);
        s = activeSession();
      }
      optimistic = applyLocalMessage({
        id: null,
        role: "user",
        type: "message",
        text,
        in_context: true,
        attachments: pending.map((a) => ({ name: a.name, type: a.type })),
        ts: Date.now(),
      });
      renderChatView();
      scrollChatToBottom();
      changed();
      const attachments = await uploadPendingAttachments(s.id, pending);
      const created = await api.post(`/sessions/${s.id}/messages`, {
        role: "user",
        type: "message",
        text,
        in_context: true,
        attachments,
      });
      clearDraft(s.id); // erst nach erfolgreichem Persistieren loeschen; Rollback stellt den Entwurf via input-Event wieder her
      // set id in-place on the optimistic message: no drop/re-add, the
      // bubble is adopted in renderChat by reference and not rebuilt
      assignLocalMessageId(optimistic, created);
      // load the session list (name/ts after the first user text) in parallel to the generation
      loadSessions().then(() => changed()).catch(() => {});
      await triggerGeneration(s);
    } catch (err) {
      if (optimistic) dropLocalMessage(optimistic);
      state.pendingAttachments.unshift(...pending);
      renderAttachments();
      input.value = text;
      input.dispatchEvent(new Event("input")); // Auto-Grow des Composer neu ausloesen
      renderChatView();
      throw err;
    }
  } finally {
    sending = false;
  }
}

export function renderHeader() {
  const s = activeSession();
  $("headerTitle").textContent = s ? `${state.appName} · ${s.name}` : state.appName;
}
