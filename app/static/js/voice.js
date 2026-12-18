// voice.js — thin adapter over the speak-web wheel's shipped JS modules, served
// at /vendor/speak-web/*. The wheel is optional: when it is not installed, the
// dynamic import fails, SPEAK_WEB is false, voiceStatus() reports "unavailable"
// and the app falls back to system speech (SpeechRecognition / speechSynthesis).

export const VOICE_UNAVAILABLE_MSG =
  "Sprachdienst nicht verfügbar – bitte Voice-Companion-Server prüfen.";

let bridge = null;
let client = null;
try {
  const [bridgeMod, clientMod] = await Promise.all([
    import("/vendor/speak-web/speak_bridge.js"),
    import("/vendor/speak-web/speak_client.js"),
  ]);
  bridge = bridgeMod.createSpeakBridge({ prefix: "/api/voice" });
  client = clientMod;
} catch {
  bridge = null;
}

export const SPEAK_WEB = !!bridge;

export async function voiceStatus() {
  // plain GET — works with or without the wheel (reports unavailable then)
  try {
    return await (await fetch("/api/voice/status")).json();
  } catch {
    return { available: false, stt: false, tts: false };
  }
}

export async function voiceAvailable() {
  const s = await voiceStatus();
  return !!s.available;
}

export function transcribeAudio(blob, language) {
  if (!bridge) return Promise.reject(new Error(VOICE_UNAVAILABLE_MSG));
  return bridge.transcribeAudio(blob, language);
}

export function synthesizeSpeech(text, language) {
  if (!bridge) return Promise.reject(new Error(VOICE_UNAVAILABLE_MSG));
  return bridge.synthesizeSpeech(text, language);
}

export function openSttStream(opts) {
  if (!bridge) throw new Error(VOICE_UNAVAILABLE_MSG);
  return bridge.openSttStream(opts);
}

// codecs from the wheel; only used on the server path, which requires the wheel
export const Pcm16Streamer = client?.Pcm16Streamer;
export const encodeWav = client?.encodeWav;
export const joinTranscript = client?.joinTranscript;
