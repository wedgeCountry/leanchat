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
  // Stream nicht sofort schliessen: das done-Event liefert das finale state (offener
  // Block verworfen) und der Poll den persistierten Stand — sonst fallen bereits
  // persistierte Bloecke kurz aus der Ansicht, bis der naechste Poll nachliefert.
  pollOnce();
}

// Live-Daten kommen ausschliesslich ueber die Service-Layer: SSE aus dem In-Memory-State
// des MessageService (GET /api/chat/stream/{sid}, versionierte state-Events mit seq).
// Der Poll (GET /api/sessions/{id}) bleibt Quelle der Wahrheit fuer den persistierten
// Stand und ueberschreibt den SSE-Stand, sobald die Generierung endet und ein Poll den
// persistierten Stand frisch gelesen hat (generating=0 + erfolgreicher Detail-Fetch).
let sseState = null; // { seq, messages, sid } — letzter Stand aus der Service-Layer
let liveStream = null;
let lastSseAt = 0; // letzter Empfang eines SSE-Events (state/chunk/ping) für den Watchdog
// Watchdog-Schwelle: > 3x server-seitiges Heartbeat (Default 15s). Eine silent
// abgestorbene Verbindung (Proxy/NAT-Timeout ohne error-Event) wird geschlossen und
// beim selben Poll-Tick neu geoeffnet (voller state beim Connect per seq-Merge).
const SSE_WATCHDOG_MS = 45_000;

// Reines Merge (testbar): state-Event (Voll-Snapshot) uebernehmen, chunk-Event (nur neue
// Fragmente) auf die Live-Bubble applizieren; jeweils nur wenn seq neuer.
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
    // Abgeschlossene Bloecke kommen in Stream-Reihenfolge -> auf die Live-Bubbles
    // (id=null) in derselben Reihenfolge abbilden und mit id/ts versehen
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

// Ein Stream-Fragment anwenden: append auf die offene Live-Bubble, neue Bubble bei
// new_block/Typwechsel. Tool-Bloecke kommen als Volltext (append=false, serverseitig gerendert).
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

// Die Ansicht folgt dem SSE-Stand, solange einer zur aktiven Session vorliegt — auch kurz
// nach Stream-Ende, wo der zuletzt gepollte Stand noch der aeltere ist; sonst wuerde die
// fertig gestreamte Bubble verschwinden, bis der naechste Poll nachliefert (Flicker +
// Scroll-Sprung). Ein SSE-Stand einer anderen Session wird ignoriert.
export function pickViewMessages(sse, messages, activeId) {
  return sse && sse.sid === activeId ? sse.messages : messages;
}

function viewMessages() {
  return pickViewMessages(sseState, state.messages, activeSession()?.id ?? null);
}

// Wendet eine Listen-Mutation zusaetzlich auf den Live-SSE-Stand an (nur wenn er zur
// aktiven Session gehoert). Ohne das Spiegeln wuerde die naechste Ansicht den alten Stand
// zeigen und eine lokal geloeschte/geaenderte Bubble kurz wieder auftauchen, bis das
// naechste SSE-Event (seq+1) vom Server ankommt.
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
      // Nur den Socket schliessen, sseState bleibt Ansicht: der naechste Poll
      // (generating=0 + frischer Fetch) ersetzt ihn durch den persistierten Stand.
      closeStreamSocket();
      pollOnce();
    }
  };
  liveStream.onerror = () => closeLiveStream();
}

// Primär chronologisch nach ts (ms; jeder Stream-Block traegt als ts seinen Abschluss-
// Zeitstempel beim Typwechsel im LLM-Stream). Bei gleichem ts zaehlt die Turn-Reihenfolge
// (jede User-Message eroeffnet einen neuen Turn); innerhalb eines Turns landet
// die finale Assistant-Message hinter ihren Sondertypen, Toolcall vor Toolresult.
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

// Lokales Uebernehmen einer erfolgreichen Mutation (keyed by id; ids sind AUTOINCREMENT-
// monoton pro Session). Der naechste Poll/Fetch bzw. das naechste SSE-Event ueberschreibt
// mit dem serverseitigen Stand. Die Mutation wird auch auf den Live-SSE-Stand gespiegelt,
// damit die Ansicht waehrend der Generierung nicht kurz den alten Stand zeigt.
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

// Optimistische Live-Message (id=null) mit der serverseitigen Antwort in-place
// aktualisieren: dasselbe Objekt liegt in state.messages und sseState, daher genuegt
// das Mutieren - die Bubble bleibt dank Referenz-Abgleich in renderChat erhalten.
export function assignLocalMessageId(m, serverMsg) {
  Object.assign(m, normalizeMessage(serverMsg));
  return m;
}

// Optimistische Live-Message (id=null) per Referenz entfernen - removeLocalMessage(null)
// wuerde alle Live-Messages treffen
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
  // id > mid ist genau die serverseitig geloeschte Menge (q_delete_messages_after);
  // Live-Messages (id=null) bleiben erhalten (null <= mid)
  const keep = (msgs) => msgs.filter((x) => x.id <= mid);
  state.messages = keep(state.messages);
  sseState = applyToLiveState(sseState, liveId(), keep);
}

// Keyed reconciliation: Bubbles werden pro Nachricht wiederverwendet und nur
// bei Aenderung aktualisiert, statt das gesamte Chat-DOM bei jedem Poll neu zu bauen.
const bubbleNodes = new Map();
let bubbleNodesSid = null;

function bubbleKey(m, idx) {
  if (m.id != null) return `msg-${m.id}`;
  return m.role === "system" ? "sys-prompt" : `live-${idx}`;
}

// Stream-Ende/Typwechsel: der offene Block (id=null, Key live-<idx>) wird persistiert
// (Key msg-<id>) und seine Bubble dafuer neu gebaut. Ohne Uebernahme faellt der vom
// Nutzer gewaehlte Expand-Modus auf defaultBubbleMode zurueck. Es gibt hoechstens einen
// Live-Block, daher genuegt der Abgleich von Rolle+Typ (testbar, nodes als Parameter).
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

// Alle gerenderten Bubbles auf die aktuelle Speech-Verfuegbarkeit nachziehen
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
  // Keys sind pro Session vergeben (msg-<id> startet pro Session bei 1): Bubbles der
  // alten Session duerfen nach einem Wechsel nicht wiederverwendet werden - auch nicht
  // deren Expand-Modus. Aus dem Map-Clear allein verschwinden die DOM-Knoten nicht.
  if (bubbleNodesSid !== (s?.id ?? null)) {
    for (const el of bubbleNodes.values()) el.remove();
    bubbleNodes.clear();
    bubbleNodesSid = s?.id ?? null;
  }
  if (!s || !messages?.length) {
    lastMessages = [];
    cancelEdit();
    // Nur Bubbles entfernen; der Session-Settings-Button bleibt als erstes Kind von #chat stehen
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
  // nur ans Ende scrollen, wenn der Nutzer bereits unten ist (Refresh/Poll
  // darf nicht hochgescrolltes Lesen unterbrechen); sonst die sichtbare
  // Position ueber einen Anker exakt halten, auch wenn Bubbles oberhalb des
  // Views durch den Stream wachsen oder neu hinzukommen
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
    // Session-System-Message identisch zum Settings-Prompt nicht doppelt rendern
    if (sysShown && isDuplicateSystemPrompt(m, sysPrompt)) continue;
    items.push({ m, showResend: m === lastUser, showEdit: m === lastUser });
  }
  const seen = new Set();
  for (const [idx, item] of items.entries()) {
    const key = bubbleKey(item.m, idx);
    seen.add(key);
    let b = bubbleNodes.get(key);
    if (!b && item.m.id != null) {
      // Die Message hatte als Live-Bubble (id=null) den Key live-<idx>; nach dem
      // Persistieren ist der Key msg-<id>. Per Referenz-Abgleich (Dasselbe Objekt)
      // wird die bestehende Bubble uebernommen statt neu gebaut (kein Flicker).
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

// Rendert die aktuelle Ansicht (SSE-Live-Stand der aktiven Session, sonst Poll-Stand) —
// refreshChat in main.js nutzt das, damit ein changed() waehrend der Generierung nicht
// den offenen Live-Block aus der Ansicht wirft.
export function renderChatView() {
  renderChat(viewMessages());
}

// Minimalismus: Kontextmenue je nach Geraet — Desktop (feiner Pointer): RECHTSKLICK
// (contextmenu) ueberschreibt das Systemmenue und oeffnet das App-Menue; Klick/Doppelklick
// oeffnen dort nichts. Touch (kein Hover): DOPPEL-Tap oeffnet das App-Menue, Langdruck bleibt
// nativ (Systemmenue + Textauswahl — Webseiten koennen dem Systemmenue keine Eintraege anhaengen).
// Einfacher Tap auf Touch schaltet zusaetzlich den Expand-Modus der Bubble zyklisch weiter
// (normal -> full -> collapsed -> normal), wie der Chevron im Normalmodus (siehe onBubbleTap).
// Laeuft eine Wiedergabe (TTS), stoppt im Minimalismus ein Doppel-Tap/Doppelklick auf eine
// Bubble bzw. die Esc-Taste die Wiedergabe (siehe onBubbleTap / initBubbleMenu).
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
  // Menue nur mit Text (keine Icons)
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
  // immer oben: Textaktionen der Bubble
  addItem("ctx-copy", "Kopieren", () => copyBubbleText(b));
  // danach die Aktionen der (versteckten) Toolbar — Kopieren ist als ctx-copy schon oben
  for (const ctl of b.querySelectorAll(".bubbleHead .iconBtn, .bubbleHead .chk")) {
    if (ctl.classList.contains("copyBtn")) continue;
    if (ctl.classList.contains("chk")) {
      // Kontext-Checkbox als Toggle mit zustandsabhaengigem Label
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
    // Tap ausserhalb des Menues und ausserhalb von Bubbles schliesst es sofort;
    // Taps auf Bubbles werden im click-Handler (onBubbleTap) als Toggle behandelt
    if (ctxMenu && !ctxMenu.contains(ev.target) && !ev.target.closest?.(".bubble")) closeBubbleCtxMenu();
  };
  document.addEventListener("pointerdown", ctxMenuDocHandler);
  document.addEventListener("keydown", (ev) => ev.key === "Escape" && closeBubbleCtxMenu(), { once: true });
}

// Nur ein kurzer Tap ohne Bewegung zaehlt — Scrollen/Pan mit dem Finger nicht. Das Menue
// oeffnet erst beim DOPPEL-Tap; der einfache Tap schaltet dafuer den Expand-Modus der Bubble
// zyklisch weiter (wie der Chevron, siehe bubbles.js). Laeuft eine Wiedergabe, stoppt der
// DOPPEL-Tap stattdessen die Wiedergabe (dann kein Menue, kein Expand-Wechsel).
// War beim pointerdown eine
// Textauswahl aktiv (System-Auswahlmenue offen), oeffnet der Tap kein Menue: er bricht die
// Auswahl ab (hadSelection wird am pointerdown gemessen, weil der Browser die Auswahl schon
// beim pointerdown kollabieren kann).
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
    // Desktop: Klick/Doppelklick oeffnen nie das Menue (das kommt vom Rechtsklick/contextmenu);
    // ein Klick bei offenem Menue schliesst es wieder. lastTap wird trotzdem gefuehrt, damit das
    // zweite pointerdown des Doppelklicks die Wortauswahl (Firefox) unterdruecken kann.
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
  // Verzoegert um das Doppel-Tap-Fenster, damit ein Doppel-Tap nicht zusaetzlich den Modus aendert;
  // Scroll-Gesten kommen hier nie an (Bewegung/Zeit siehe oben) und bleiben unberuehrt.
  cancelPendingModeTap();
  pendingModeTap = {
    bubble: b,
    timer: setTimeout(() => {
      pendingModeTap = null;
      setBubbleMode(b, nextBubbleMode(b.dataset.mode || "normal", b._normalTruncated));
    }, DBL_TAP_MAX_MS),
  };
}

// Desktop: Rechtsklick auf eine Bubble ueberschreibt das System-Kontextmenue durch das App-Menue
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
    // Doppel-Tap auf derselben Bubble: zweites pointerdown canceln — das ist das Systemdefault,
    // das in Firefox das Wort unter dem Tap selektiert. click/dblclick feuern trotzdem (Pointer-Events-Spec)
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

// Select-All innerhalb einer Bubble (Ctrl/Cmd+A bzw. Systemmenue "Alles auswaehlen") selektiert
// nur den Bubble-Text, nicht die ganze App; die normale Textauswahl (Ziehen/Langdruck) bleibt nativ.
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

// Das native "Alles auswaehlen" (Android-Systemmenue/WebView) feuert kein zuverlaessig
// cancelbares selectall-Event, sondern setzt direkt eine dokumentweite Auswahl, die im
// selectionchange landet - deshalb die Rueckbegrenzung auf die Bubble auch dort.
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

// Edit-Modus: id der Nutzernachricht, die gerade im Edit-Overlay bearbeitet wird
let editingMessageId = null;

export function cancelEdit() {
  if (editingMessageId == null) return;
  editingMessageId = null;
  $("editOverlay").classList.remove("open");
}

// Edit-Overlay: Modal im Bubble-Stil mit Textarea sowie Senden-/Abbrechen-Buttons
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
      // Enter sendet immer (Shift+Enter = Zeilenumbruch)
      e.preventDefault();
      if (editingMessageId != null) void submitEdit(editingMessageId, ta.value);
    }
  });
}

// Bearbeiten und Erneut-senden teilen sich diesen Pfad: patchen, alles danach loeschen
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

// Generierung nach dem Senden/Bearbeiten anstossen (serverseitige Hintergrund-Task).
async function triggerGeneration(s) {
  renderChat(viewMessages()); // lokal gepflegte History (send/resubmit) direkt rendern
  scrollChatToBottom(); // nach dem Absenden direkt zur neuen Nachricht/Antwort springen
  try {
    // Chat-History baut der Server aus der Session-DB (gueltiges LLM-Format inkl. Tool-Calls);
    // Modell/Verbindung kommen serverseitig aus dem Session-/Standard-Tile
    await api.post("/chat", { session_id: s.id });
  } catch (err) {
    if (err.status === 409) {
      // Es laeuft bereits eine Generierung (z. B. Doppel-POST): kein Fehler persistieren,
      // sondern an den laufenden Stream anhaengen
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

// Absenden aus dem Edit-Overlay (Senden-Button oder Enter)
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

// Polling des Server-seitigen Generierungsstands: die LLM-Generierung laeuft
// serverseitig in einer Hintergrund-Task und wird in die Session persistiert.
// Dadurch geht nichts verloren, wenn die App in den Hintergrund wechselt.
const POLL_MS = 1200;
let pollTimer = null;
let pollInFlight = false;

// Manifest-Sync: das Manifest traegt nur (id, ts, generating) pro Message - nur Messages
// mit divergierendem ts werden einzeln nachgeladen; danach ist der Client-Stand aktuell.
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
    // Watchdog: zu lange kein SSE-Event -> Verbindung silent abgestorben; Socket
    // schliessen (sseState bleibt fuer den seq-Merge beim Reconnect), der Poll
    // oeffnet direkt im Anschluss neu und faellt ggf. auf /messages/generating zurueck
    if (liveStream && Date.now() - lastSseAt > SSE_WATCHDOG_MS) closeStreamSocket();
    if (generating && s && !liveStream) openLiveStream(s);
    let synced = false;
    if (s) {
      try {
        if (state.messagesSid !== s.id || state.messages.length === 0) {
          // Voller Stand nur bei Session-Wechsel/erstem Laden - nie im Poll-Loop
          const detail = await api.get(`/sessions/${s.id}`);
          state.messages = normalizeMessages(detail.messages);
          state.messagesSid = s.id;
        } else {
          await syncFromManifest(s.id, await api.get(`/sessions/${s.id}/manifest`));
        }
        synced = true;
      } catch {}
    }
    // Ohne offenen SSE-Stream (z. B. Verbindungsabbruch): Chunks der generierenden
    // Message direkt pollen (replace auf die Live-Bubble)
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
      // SSE-Stand erst verwerfen, wenn der Poll den persistierten Stand frisch gelesen
      // hat — sonst faellt die Ansicht nach Stream-Ende auf den aelteren Poll-Stand zurueck
      if (synced) sseState = null;
    }
    const view = viewMessages();
    if (JSON.stringify(view) !== JSON.stringify(lastMessages)) renderChat(view);
    // Poll-Loop solange die *offene* Session generiert oder der letzte Sync fehlschlug
    // (sonst bliebe bei generating 1->0 ein veralteter SSE-Stand bis zum Refresh stehen) -
    // eine Generierung im Hintergrund darf ein idle Tab nicht zum Dauer-Poll zwingen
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

// In-Flight-Guard fuer send(): streaming/generating werden erst am Ende von send()
// gesetzt und die Chat-Zeile wird erst nach den ersten awaits geleert - ein zweiter
// Aufruf im selben Fenster (Doppel-Tap auf Senden, Enter direkt nach der Browser-
// Diktation plus Tap) darf dieselbe Nachricht nicht erneut POSTen.
let sending = false;

export async function send() {
  // auch serverseitig laufendes generating (z. B. nach Reload) zeigt Abbrechen statt Senden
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
    // Optimistisch: Composer sofort leeren und die eigene Nachricht als Live-Message
    // (id=null) rendern, statt auf Upload/Persist/POST /chat zu warten; bei Fehler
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
      // id in-place auf der optimistischen Message setzen: kein Drop/Re-Add, die
      // Bubble wird in renderChat per Referenz uebernommen und nicht neu gebaut
      assignLocalMessageId(optimistic, created);
      // Session-Liste (Name/Ts nach dem ersten User-Text) parallel zur Generierung laden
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
