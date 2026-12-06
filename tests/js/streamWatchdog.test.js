import test from "node:test";
import assert from "node:assert/strict";
import { pollOnce, stopPolling, closeLiveStream } from "../../app/static/js/chat.js";
import { state } from "../../app/static/js/state.js";

// Regression-Tests fuer den SSE-Watchdog und den Poll-Loop bei generating 1->0:
// 1) Eine silent abgestorbene SSE-Verbindung (Timeout ohne error-Event) muss vom
//    Watchdog geschlossen und beim naechsten Poll neu geoeffnet werden.
// 2) ping-Events halten die Liveness aktuell (kein Watchdog bei ankommenden pings).
// 3) Schlaegt der Manifest-Sync genau beim Flip generating 1->0 fehl, darf der
//    Poll-Loop nicht stoppen (sonst bleibt die id=null Live-Bubble bis zum Refresh stehen).

const lsStore = new Map();
globalThis.localStorage = {
  getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
  setItem: (k, v) => lsStore.set(k, String(v)),
  removeItem: (k) => lsStore.delete(k),
};

function makeClassList() {
  const set = new Set();
  return { add: (c) => set.add(c), remove: (c) => set.delete(c), toggle: (c, on) => (on ? set.add(c) : set.delete(c)), contains: (c) => set.has(c) };
}
function fakeNode() {
  return {
    id: "", className: "", dataset: {}, style: {}, classList: makeClassList(),
    scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    children: [], value: "", innerHTML: "", textContent: "",
    appendChild(c) { this.children.push(c); return c; },
    insertBefore() {}, remove() {}, addEventListener() {}, removeEventListener() {},
    dispatchEvent() {}, focus() {}, click() {}, setSelectionRange() {},
    getBoundingClientRect: () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }),
    querySelector: () => fakeNode(), querySelectorAll: () => [], closest: () => null,
  };
}

function installHarness(cfg = { generating: 1, manifestFails: 0 }) {
  const saved = {
    doc: globalThis.document, fetch: globalThis.fetch, eventSource: globalThis.EventSource,
    setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval, dateNow: Date.now,
    sessions: state.sessions, activeId: state.activeId, messages: state.messages,
    messagesSid: state.messagesSid, streaming: state.streaming, settings: state.settings,
  };
  const elements = { input: fakeNode(), attachments: fakeNode(), chat: fakeNode(), sendBtn: fakeNode(), progress: fakeNode(), abortBtnSide: fakeNode() };
  globalThis.document = {
    getElementById: (id) => elements[id] ?? null,
    createElement: () => fakeNode(),
    querySelector: () => fakeNode(),
    querySelectorAll: () => [],
    addEventListener: () => {},
    dispatchEvent: () => {},
    hidden: false,
  };
  const streams = [];
  globalThis.EventSource = class {
    constructor(url) { this.url = url; this.onmessage = null; this.onerror = null; this.closed = false; streams.push(this); }
    close() { this.closed = true; }
  };
  const counters = { interval: 0, clear: 0 };
  globalThis.setInterval = () => { counters.interval++; return 1; };
  globalThis.clearInterval = () => { counters.clear++; };
  let now = 1_000_000;
  Date.now = () => now;

  const persisted = { id: 1, role: "user", type: "message", text: "Frage", in_context: true, ts: 1000 };
  const live = { id: null, role: "assistant", type: "message", text: "Live-Teil", in_context: true, ts: 0 };
  const fetched = [];
  globalThis.fetch = async (url) => {
    fetched.push(url);
    const json = (body, ok = true, status = 200) => ({ ok, status, json: async () => body, text: async () => (ok ? JSON.stringify(body) : "boom") });
    if (url === "/api/sessions") return json([{ id: "s1", name: "S", generating: cfg.generating, ts: 1 }]);
    if (url === "/api/sessions/s1/manifest") {
      if (cfg.manifestFails > 0) { cfg.manifestFails--; return json({}, false, 500); }
      return json({ id: "s1", name: "S", ts: 1, generating: cfg.generating, messages: [{ id: 1, ts: 1000, generating: false }, { id: null, ts: 0, generating: true }] });
    }
    if (url === "/api/sessions/s1/messages/generating") return json({ seq: 42, message: live });
    if (url === "/api/sessions/s1") return json({ id: "s1", messages: [persisted] });
    throw new Error("unerwarteter fetch: " + url);
  };

  state.sessions = [{ id: "s1", name: "S", generating: cfg.generating, ts: 1 }];
  state.activeId = "s1";
  state.messages = [{ ...persisted, inContext: true }];
  state.messagesSid = "s1";
  state.streaming = false;
  state.settings = { ...saved.settings };

  return {
    cfg, streams, counters, fetched, persisted, live, elements,
    advance: (ms) => { now += ms; },
    restore() {
      stopPolling();
      closeLiveStream();
      globalThis.document = saved.doc;
      globalThis.fetch = saved.fetch;
      globalThis.EventSource = saved.eventSource;
      globalThis.setInterval = saved.setInterval;
      globalThis.clearInterval = saved.clearInterval;
      Date.now = saved.dateNow;
      Object.assign(state, { sessions: saved.sessions, activeId: saved.activeId, messages: saved.messages, messagesSid: saved.messagesSid, streaming: saved.streaming, settings: saved.settings });
    },
  };
}

test("Watchdog: silent abgestorbene SSE-Verbindung wird geschlossen und beim naechsten Poll neu geoeffnet", async () => {
  const h = installHarness({ generating: 1 });
  try {
    await pollOnce();
    assert.equal(h.streams.length, 1, "erster Poll oeffnet den SSE-Stream");
    h.streams[0].onmessage({ data: JSON.stringify({ type: "state", seq: 10, messages: [h.persisted, h.live] }) });

    // Verbindung stirbt silent (Proxy/NAT-Timeout ohne error-Event): lange keine Events
    h.advance(10 * 60 * 1000);
    await pollOnce();

    assert.equal(h.streams[0].closed, true, "Watchdog schliesst den toten Stream");
    assert.equal(h.streams.length, 2, "derselbe Poll-Tick oeffnet die Verbindung neu (voller state beim Connect)");
  } finally {
    h.restore();
  }
});

test("ping-Events halten die Liveness aktuell - der Watchdog schlaegt nicht an", async () => {
  const h = installHarness({ generating: 1 });
  try {
    await pollOnce();
    assert.equal(h.streams.length, 1);
    h.streams[0].onmessage({ data: JSON.stringify({ type: "state", seq: 10, messages: [h.persisted, h.live] }) });
    h.advance(10 * 60 * 1000);
    h.streams[0].onmessage({ data: JSON.stringify({ type: "ping" }) }); // frisches Lebenszeichen
    h.advance(30 * 1000); // seit dem letzten Event nur 30s - unter der Watchdog-Schwelle (45s)
    await pollOnce();
    assert.equal(h.streams.length, 1, "kein neuer Stream, solange pings ankommen");
    assert.equal(h.streams[0].closed, false);
  } finally {
    h.restore();
  }
});

test("generating 1->0 mit fehlgeschlagenem Manifest-Sync stoppt den Poll-Loop nicht", async () => {
  const h = installHarness({ generating: 1, manifestFails: 0 });
  try {
    await pollOnce();
    assert.ok(h.counters.interval > 0, "Poll-Loop laeuft waehrend generating=1");
    h.streams[0].onmessage({ data: JSON.stringify({ type: "state", seq: 10, messages: [h.persisted, h.live] }) });

    // Server beendet die Generierung; genau in diesem Tick schlaegt der Manifest-Fetch einmal fehl
    h.cfg.generating = 0;
    h.cfg.manifestFails = 1;
    await pollOnce();

    assert.equal(h.counters.clear, 0, "Poll-Loop darf bei fehlgeschlagenem Sync nicht gestoppt werden (Loop laeuft bereits, clearInterval 0)");
    assert.equal(h.streams[0].closed, true, "SSE-Socket wird bei generating=0 geschlossen");

    // naechster Tick mit wieder funktionierendem Manifest heilt den Stand und stoppt sauber
    await pollOnce();
    assert.ok(h.counters.clear > 0, "nach erfolgreichem Sync bei generating=0 stoppt der Loop");
  } finally {
    h.restore();
  }
});

test("SSE chunk-Events werden per onmessage auf die Live-Ansicht appliziert (kein Drop)", async () => {
  const h = installHarness({ generating: 1 });
  try {
    await pollOnce();
    assert.equal(h.streams.length, 1);
    const chat = h.elements.chat;
    h.streams[0].onmessage({ data: JSON.stringify({ type: "state", seq: 10, messages: [h.persisted] }) });
    const before = chat.children.length;
    h.streams[0].onmessage({ data: JSON.stringify({ type: "chunk", seq: 11, chunks: [{ kind: "message", text: "Hallo", append: true, new_block: true }] }) });
    assert.ok(chat.children.length > before, "chunk-Event mit new_block muss die Live-Ansicht rendern (kein Drop mehr)");
  } finally {
    h.restore();
  }
});
