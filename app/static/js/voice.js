import { api, parseErrorResponse } from "./api.js";

export const VOICE_UNAVAILABLE_MSG =
  "Sprachdienst nicht verfügbar – bitte Voice-Companion-Server prüfen.";

export async function voiceStatus() {
  try {
    return await api.get("/voice/status");
  } catch {
    return { available: false, stt: false, tts: false };
  }
}

export async function voiceAvailable() {
  const s = await voiceStatus();
  return !!s.available;
}

export async function transcribeAudio(blob, language) {
  const fd = new FormData();
  fd.append("file", blob, "recording.wav");
  const params = language ? `?language=${encodeURIComponent(language)}` : "";
  const res = await fetch("/api/voice/stt" + params, { method: "POST", body: fd });
  if (res.status === 503) throw new Error(VOICE_UNAVAILABLE_MSG);
  if (!res.ok) throw new Error(await parseErrorResponse(res, "Spracheingabe fehlgeschlagen."));
  const data = await res.json();
  return data.text || "";
}

export async function synthesizeSpeech(text, language) {
  const res = await fetch("/api/voice/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(language ? { text, language } : { text }),
  });
  if (res.status === 503) throw new Error(VOICE_UNAVAILABLE_MSG);
  if (!res.ok) throw new Error(await parseErrorResponse(res, "Vorlesen fehlgeschlagen."));
  return await res.blob();
}

// Fuegt finalen und interimären Transkript-Text zusammen (ein Leerzeichen dazwischen).
export function joinTranscript(final, partial) {
  if (final && partial) return final + " " + partial;
  return final || partial || "";
}

// Wandelt einen Float32-Audiostream per linearer Interpolation auf outputRate
// herunter und liefert PCM16-Chunks (ArrayBuffer) mit chunkMs Inhalt.
export class Pcm16Streamer {
  constructor(inputRate, outputRate = 16000, chunkMs = 100) {
    if (!(inputRate > 0) || !(outputRate > 0)) throw new Error("ungueltige Sample-Rate");
    this._step = inputRate / outputRate;
    this._chunkSize = Math.max(1, Math.round((outputRate * chunkMs) / 1000));
    this._in = new Float32Array(0);
    this._next = 0;
    this._out = [];
  }

  push(samples) {
    if (!samples || !samples.length) return null;
    const merged = new Float32Array(this._in.length + samples.length);
    merged.set(this._in, 0);
    merged.set(samples, this._in.length);
    this._in = merged;
    while (this._next < this._in.length - 1) {
      const i = Math.floor(this._next);
      const t = this._next - i;
      const s = this._in[i] * (1 - t) + this._in[i + 1] * t;
      this._out.push(s < -1 ? -1 : s > 1 ? 1 : s);
      this._next += this._step;
    }
    const drop = Math.floor(this._next) - 1;
    if (drop > 0) {
      this._in = this._in.slice(drop);
      this._next -= drop;
    }
    if (this._out.length < this._chunkSize) return null;
    return this._take(this._chunkSize);
  }

  flush() {
    if (!this._out.length) return null;
    return this._take(this._out.length);
  }

  _take(n) {
    const pcm = new Int16Array(n);
    for (let k = 0; k < n; k++) {
      const s = this._out[k];
      pcm[k] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    this._out.splice(0, n);
    return pcm.buffer;
  }
}

// WebSocket-Client fuer den Streaming-STT-Proxy des Backends (/api/voice/stt/stream).
// PCM16-Chunks (16 kHz mono) werden gesendet, JSON-Events (partial/final/done) empfangen.
export function openSttStream({ language, onEvent, onError } = {}) {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const params = language ? `?language=${encodeURIComponent(language)}` : "";
  const ws = new WebSocket(`${scheme}://${location.host}/api/voice/stt/stream${params}`);
  let settle;
  const done = new Promise((res) => (settle = res));
  ws.onmessage = (e) => {
    if (typeof e.data !== "string") return;
    let ev;
    try {
      ev = JSON.parse(e.data);
    } catch {
      return;
    }
    if (ev.type === "done") settle(true);
    else if (ev.type === "error") {
      onError?.(ev.message || "Spracheingabe fehlgeschlagen.");
      settle(false);
    } else onEvent?.(ev);
  };
  ws.onerror = () => {
    onError?.();
    settle(false);
  };
  ws.onclose = () => settle(false);
  return {
    get open() {
      return ws.readyState === WebSocket.OPEN;
    },
    send: (data) => {
      if (ws.readyState === WebSocket.OPEN) ws.send(data);
    },
    end: () => {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "end" }));
    },
    waitDone: (ms = 10000) => Promise.race([done, new Promise((r) => setTimeout(() => r(false), ms))]),
    close: () => {
      try {
        ws.close();
      } catch {}
    },
  };
}

export function encodeWav(samples, sampleRate) {
  const buf = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buf);
  const writeStr = (offset, s) => {
    for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i));
  };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, samples.length * 2, true);
  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([view], { type: "audio/wav" });
}
