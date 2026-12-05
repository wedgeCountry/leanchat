import test from "node:test";
import assert from "node:assert/strict";
import {
  encodeWav,
  voiceStatus,
  voiceAvailable,
  transcribeAudio,
  synthesizeSpeech,
  joinTranscript,
  openSttStream,
  Pcm16Streamer,
  VOICE_UNAVAILABLE_MSG,
} from "../../app/static/js/voice.js";

test("encodeWav erzeugt gueltigen RIFF/WAVE-Header", async () => {
  const samples = new Float32Array([0, 0.5, -0.5, 1, -1]);
  const blob = encodeWav(samples, 16000);
  assert.equal(blob.type, "audio/wav");
  const buf = new DataView(await blob.arrayBuffer());
  const str = (o, n) => String.fromCharCode(...new Uint8Array(buf.buffer, o, n));
  assert.equal(str(0, 4), "RIFF");
  assert.equal(str(8, 4), "WAVE");
  assert.equal(str(12, 4), "fmt ");
  assert.equal(str(36, 4), "data");
  assert.equal(buf.getUint32(4, true), 36 + samples.length * 2);
  assert.equal(buf.getUint32(24, true), 16000);
  assert.equal(buf.getUint16(22, true), 1);
  assert.equal(buf.getUint16(34, true), 16);
  assert.equal(buf.getUint32(40, true), samples.length * 2);
  assert.equal(buf.getInt16(44, true), 0);
  assert.equal(buf.getInt16(46, true), 16383);
  assert.equal(buf.getInt16(48, true), Math.round(-0.5 * 0x8000));
});

function mockFetch(impl) {
  const calls = [];
  globalThis.fetch = async (url, opts) => {
    calls.push({ url, opts });
    return impl(url, opts);
  };
  return calls;
}

test("voiceAvailable true bei available status", async () => {
  mockFetch(async () => ({ ok: true, json: async () => ({ available: true, stt: true, tts: true }) }));
  assert.equal(await voiceAvailable(), true);
});

test("voiceAvailable false bei Netzwerkfehler", async () => {
  mockFetch(async () => {
    throw new Error("network down");
  });
  const s = await voiceStatus();
  assert.deepEqual(s, { available: false, stt: false, tts: false });
  assert.equal(await voiceAvailable(), false);
});

test("transcribeAudio postet Multipart und liefert Text", async () => {
  const calls = mockFetch(async () => ({ ok: true, json: async () => ({ text: "Hallo", language: "de" }) }));
  const blob = new Blob([new Uint8Array([1, 2, 3])], { type: "audio/wav" });
  const text = await transcribeAudio(blob);
  assert.equal(text, "Hallo");
  assert.equal(calls[0].url, "/api/voice/stt");
  assert.equal(calls[0].opts.method, "POST");
  assert.ok(calls[0].opts.body instanceof FormData);
});

test("transcribeAudio wirft Service-nicht-verfuegbar bei 503", async () => {
  mockFetch(async () => ({ ok: false, status: 503, text: async () => JSON.stringify({ detail: "Sprachdienst nicht verfügbar" }) }));
  await assert.rejects(() => transcribeAudio(new Blob([])), (err) => err.message === VOICE_UNAVAILABLE_MSG);
});

test("synthesizeSpeech postet JSON und liefert Blob", async () => {
  const calls = mockFetch(async () => ({ ok: true, blob: async () => new Blob([new Uint8Array([9])]) }));
  const blob = await synthesizeSpeech("Hallo Welt", "de");
  assert.equal(blob.size, 1);
  assert.equal(calls[0].url, "/api/voice/tts");
  assert.deepEqual(JSON.parse(calls[0].opts.body), { text: "Hallo Welt", language: "de" });
});

test("synthesizeSpeech wirft Service-nicht-verfuegbar bei 503", async () => {
  mockFetch(async () => ({ ok: false, status: 503, text: async () => "" }));
  await assert.rejects(() => synthesizeSpeech("x"), (err) => err.message === VOICE_UNAVAILABLE_MSG);
});

test("joinTranscript fuegt mit Leerzeichen zusammen", () => {
  assert.equal(joinTranscript("Hallo", "Welt"), "Hallo Welt");
  assert.equal(joinTranscript("Hallo", ""), "Hallo");
  assert.equal(joinTranscript("", "Welt"), "Welt");
  assert.equal(joinTranscript("", ""), "");
});

test("Pcm16Streamer resampelt 48 kHz linear auf 16 kHz PCM16", () => {
  const s = new Pcm16Streamer(48000, 16000, 100);
  const pcm = s.push(new Float32Array(4800).fill(0.5));
  assert.ok(pcm instanceof ArrayBuffer);
  assert.equal(pcm.byteLength, 1600 * 2); // 100 ms @ 16 kHz
  const view = new DataView(pcm);
  for (let i = 0; i < 1600; i++) assert.equal(view.getInt16(i * 2, true), 16383); // 0.5*0x7fff abgeschnitten wie in encodeWav
  assert.equal(s.push(new Float32Array(10)), null); // zu wenig fuer einen Chunk
  const rest = s.flush();
  assert.ok(rest instanceof ArrayBuffer);
  assert.ok(rest.byteLength < 1600 * 2 && rest.byteLength > 0);
});

test("Pcm16Streamer interpoliert bei nicht-ganzzahligem Verhaeltnis", () => {
  const s = new Pcm16Streamer(44100, 16000, 100);
  const input = new Float32Array(4410);
  for (let i = 0; i < input.length; i++) input[i] = i / input.length; // Rampe 0..~1
  const pcm = s.push(input);
  assert.ok(pcm);
  const view = new DataView(pcm);
  const first = view.getInt16(0, true);
  const second = view.getInt16(2, true);
  assert.ok(second > first, "Rampe muss monoton steigen");
  assert.ok(first >= 0 && second <= 0x7fff);
});

test("Pcm16Streamer ist bei gleicher Rate nahezu identisch", () => {
  const s = new Pcm16Streamer(16000, 16000, 100);
  const input = new Float32Array(1601);
  for (let i = 0; i < input.length; i++) input[i] = -1 + (2 * i) / input.length;
  const pcm = s.push(input);
  assert.ok(pcm instanceof ArrayBuffer);
  assert.equal(pcm.byteLength, 1600 * 2);
  const view = new DataView(pcm);
  assert.equal(view.getInt16(0, true), -0x8000);
  assert.ok(view.getInt16(1598 * 2, true) > 0);
});

test("Pcm16Streamer lehnt ungueltige Raten ab", () => {
  assert.throws(() => new Pcm16Streamer(0, 16000));
  assert.throws(() => new Pcm16Streamer(48000, -1));
});

test("openSttStream baut URL, verteilt Events und end() sendet Kontrollframe", async () => {
  const sent = [];
  class FakeWS {
    static OPEN = 1;
    constructor(url) {
      this.url = url;
      this.readyState = FakeWS.OPEN;
      FakeWS.last = this;
    }
    send(d) {
      sent.push(d);
    }
    close() {
      this.readyState = 3;
      this.onclose?.();
    }
  }
  globalThis.WebSocket = FakeWS;
  globalThis.location = { protocol: "http:", host: "chat.local" };
  try {
    const events = [];
    const stt = openSttStream({ language: "de", onEvent: (e) => events.push(e) });
    assert.equal(FakeWS.last.url, "ws://chat.local/api/voice/stt/stream?language=de");
    FakeWS.last.onmessage({ data: JSON.stringify({ type: "partial", text: "Hal", language: "de" }) });
    FakeWS.last.onmessage({ data: "gar kein json" });
    FakeWS.last.onmessage({ data: JSON.stringify({ type: "done" }) });
    assert.deepEqual(events, [{ type: "partial", text: "Hal", language: "de" }]);
    assert.equal(await stt.waitDone(50), true);
    stt.end();
    assert.deepEqual(JSON.parse(sent[0]), { type: "end" });
    assert.equal(stt.open, true);
  } finally {
    delete globalThis.WebSocket;
    delete globalThis.location;
  }
});

test("openSttStream error-Event ruft onError und waitDone loest false auf", async () => {
  class FakeWS {
    static OPEN = 1;
    constructor(url) {
      this.url = url;
      this.readyState = FakeWS.OPEN;
      FakeWS.last = this;
    }
    send() {}
    close() {
      this.readyState = 3;
    }
  }
  globalThis.WebSocket = FakeWS;
  globalThis.location = { protocol: "https:", host: "chat.local" };
  try {
    const errors = [];
    const stt = openSttStream({ onError: (m) => errors.push(m) });
    assert.equal(FakeWS.last.url, "wss://chat.local/api/voice/stt/stream");
    FakeWS.last.onmessage({ data: JSON.stringify({ type: "error", message: "kaputt" }) });
    assert.deepEqual(errors, ["kaputt"]);
    assert.equal(await stt.waitDone(50), false);
  } finally {
    delete globalThis.WebSocket;
    delete globalThis.location;
  }
});
