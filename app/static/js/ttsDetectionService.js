import { state } from "./state.js";
import { speechControlsVisible } from "./visibility.js";
import { voiceStatus, synthesizeSpeech, VOICE_UNAVAILABLE_MSG } from "./voice.js";

export const SPEECH_MODES = ["system", "server", "none"];

export const SYSTEM_UNAVAILABLE_MSG = "System-Sprachdienst im Browser nicht verfügbar.";
export const SPEECH_UNAVAILABLE_MSG = "Sprachdienst nicht verfügbar.";

export function speechMode() {
  return SPEECH_MODES.includes(state.settings.speech_mode) ? state.settings.speech_mode : "server";
}

export function systemSttAvailable() {
  return !!(window.SpeechRecognition || window.webkitSpeechRecognition);
}

export function systemTtsAvailable() {
  return "speechSynthesis" in window;
}

export async function refreshSpeechAvailability() {
  state.speech.systemStt = systemSttAvailable();
  state.speech.systemTts = systemTtsAvailable();
  const s = await voiceStatus();
  state.speech.serverStt = !!s.stt;
  state.speech.serverTts = !!s.tts;
  // re-apply to the UI (microphone/speaker buttons) immediately, not only on the next render
  if (typeof document !== "undefined")
    document.dispatchEvent(new CustomEvent("leanchat:speech-availability"));
  return state.speech;
}

// Availability comes only from speechControlsVisible (visibility.js)
function modeAvailableFor(mode, kind) {
  return speechControlsVisible(mode, kind, state.speech);
}

// Effective mode: selected mode, fallback to the other mode when the
// selected one is unavailable (e.g. server down -> browser), otherwise "none".
export function effectiveModeFor(kind) {
  const mode = speechMode();
  if (mode === "none") return "none";
  if (modeAvailableFor(mode, kind)) return mode;
  const other = mode === "system" ? "server" : "system";
  if (modeAvailableFor(other, kind)) return other;
  return "none";
}

export function controlsVisible(kind) {
  return speechControlsVisible(speechMode(), kind, state.speech);
}

export async function selectedModeAvailable(kind) {
  const mode = speechMode();
  if (mode === "system") return kind === "stt" ? systemSttAvailable() : systemTtsAvailable();
  if (mode === "server") {
    const s = await voiceStatus();
    return kind === "stt" ? !!s.stt : !!s.tts;
  }
  return false;
}

// Processes only the new results from resultIndex (already processed results
// are not counted again -> no duplicates) and returns final+interim.
export function mergeTranscript(finalSoFar, results, resultIndex) {
  let final = finalSoFar || "";
  let interim = "";
  for (let i = resultIndex; i < results.length; i++) {
    const r = results[i];
    const t = r?.[0]?.transcript || "";
    if (r?.isFinal) final += t;
    else interim += t;
  }
  return { final, text: final + interim };
}

export function speechStatusLabel(mode, speech) {
  if (mode === "none") return { text: "Deaktiviert", cls: "" };
  const stt = mode === "system" ? !!speech?.systemStt : !!speech?.serverStt;
  const tts = mode === "system" ? !!speech?.systemTts : !!speech?.serverTts;
  if (stt && tts) return { text: "Verfügbar", cls: "ok" };
  // pro Richtung unterschiedlich (z.B. Firefox: speechSynthesis ja, SpeechRecognition nein)
  if (stt || tts) return { text: stt ? "Nur STT verfügbar" : "Nur TTS verfügbar", cls: "err" };
  const other = mode === "system" ? "server" : "system";
  const otherAvail =
    other === "system" ? !!(speech?.systemStt && speech?.systemTts) : !!(speech?.serverStt && speech?.serverTts);
  if (otherAvail)
    return { text: "Nicht verfügbar – Fallback: " + (other === "system" ? "System-API" : "Server"), cls: "err" };
  return { text: "Nicht verfügbar", cls: "err" };
}

// Single source of truth for the settings menu: label for the selected mode.
export function statusLabel(mode) {
  return speechStatusLabel(mode, state.speech);
}

let activeAudio = null;
let systemSpeaking = false;

// Hook for the recording module (recorder.js): speak() stops a running
// recording without the modules having to import cyclically.
let recordingStopper = null;
export function registerRecordingStopper(fn) {
  recordingStopper = fn;
}
export function stopRecording(opts) {
  if (recordingStopper) recordingStopper(opts);
}

export function isSpeaking() {
  return !!activeAudio || systemSpeaking;
}

export function stopSpeech() {
  if (activeAudio) {
    activeAudio.__stopped = true; // pause() unterbricht play() -> AbortError ist gewollt
    activeAudio.pause();
    activeAudio = null;
  }
  if (systemSpeaking) {
    systemSpeaking = false;
    try {
      speechSynthesis.cancel();
    } catch {}
  }
  document.querySelectorAll(".ttsBtn.on").forEach((x) => x.classList.remove("on"));
}

// TTS action incl. mode detection: system -> speechSynthesis, server -> voice
// companion. onError(reason) is called when the mode is unavailable / on error.
export async function speak(text, btn, { onError } = {}) {
  const mode = effectiveModeFor("tts");
  if (mode === "none" || !controlsVisible("tts")) {
    await onError?.(SPEECH_UNAVAILABLE_MSG);
    return;
  }
  if (!(await selectedModeAvailable("tts"))) {
    await onError?.(mode === "system" ? SYSTEM_UNAVAILABLE_MSG : VOICE_UNAVAILABLE_MSG);
    return;
  }
  // stop the running recording and discard the buffer (playback wins over STT)
  stopRecording({ discard: true });
  if (mode === "system") {
    const u = new SpeechSynthesisUtterance(text || "");
    u.lang = "de-DE";
    systemSpeaking = true;
    const done = () => {
      systemSpeaking = false;
      btn?.classList.remove("on");
    };
    u.onend = done;
    u.onerror = done;
    btn?.classList.add("on");
    speechSynthesis.speak(u);
    return;
  }
  const audio = new Audio();
  // mark as active immediately so that a quick second click stops
  activeAudio = audio;
  btn?.classList.add("on");
  try {
    const blob = await synthesizeSpeech(text || "");
    if (activeAudio !== audio) return; // inzwischen per stopSpeech() gestoppt
    audio.src = URL.createObjectURL(blob);
    audio.onended = () => {
      btn?.classList.remove("on");
      if (activeAudio === audio) activeAudio = null;
    };
    audio.onerror = audio.onended;
    await audio.play();
  } catch (err) {
    if (audio.__stopped) return; // durch stopSpeech() gewollt beendet -> kein Fehler
    if (activeAudio === audio) activeAudio = null;
    btn?.classList.remove("on");
    // Short error message (3s) instead of a blocking overlay
    await onError?.(err.message || "Vorlesen fehlgeschlagen.", 3000);
  }
}
