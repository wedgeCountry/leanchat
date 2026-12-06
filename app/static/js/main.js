import { api } from "./api.js";
import { state, activeSession, normalizeMessages, setActiveId } from "./state.js";
import { $ } from "./util.js";
import { initViewHistory, pushView, replaceView, sessionIdFromPath } from "./visits.js";
import { loadSessions, renderSessions, newSession } from "./sessions.js";
import { abortStream, initBubbleMenu, initBubbleSelectAll, initEditOverlay, pollOnce, renderChatView, renderHeader, send, setStreamingUI, syncAllBubbleTts } from "./chat.js";
import { isToolbarMinimal } from "./visibility.js";
import { addAttachments } from "./attachments.js";
import { initSettings, loadSettings, openSettings } from "./settings.js";
import { initModels, loadModels } from "./models.js";
import { initSessionSettings, pickSessionSettings } from "./sessionSettings.js";
import { initConfirm } from "./confirm.js";
import { controlsVisible, refreshSpeechAvailability } from "./ttsDetectionService.js";
import { onMicClick } from "./recorder.js";
import { initPartials } from "./html.js";
import { initGlobalErrorHandling } from "./errors.js";
import { initViewportSync } from "./viewport.js";
import { setSideHidden, initSidePanelHistory } from "./sidePanel.js";
import { saveDraft, syncDraftInput } from "./drafts.js";
import { applyEmbedMode } from "./embed.js";

export function isMobileInput() {
  return (
    (window.matchMedia && window.matchMedia("(hover: none) and (pointer: coarse)").matches) ||
    "ontouchstart" in window
  );
}

async function refreshChat() {
  const s = activeSession();
  if (!s) {
    state.messages = [];
    state.messagesSid = null;
    state.sessionSettings = {};
  } else if (state.messagesSid !== s.id) {
    // Load session detail only on session switch; the client maintains mutations locally (chat.js)
    state.messagesSid = s.id;
    state.messages = [];
    try {
      const detail = await api.get(`/sessions/${s.id}`);
      state.messages = normalizeMessages(detail.messages);
      state.sessionSettings = pickSessionSettings(detail.settings);
    } catch {
      state.messagesSid = null; // naechster Aufruf versucht es erneut
    }
  }
  renderChatView(); // SSE-Live-Stand (falls aktiv) statt des evtl. aelteren Poll-Stands
}

function applyComposerButtons() {
  $("attachBtn").classList.toggle("u-hidden", state.settings.show_file_button === false);
  $("camBtn").classList.toggle("u-hidden", state.settings.show_image_button === false);
  $("micBtn").classList.toggle("u-hidden", !controlsVisible("stt"));
}

function renderAll() {
  document.documentElement.classList.toggle("bubbles-minimal", isToolbarMinimal(state.settings));
  $("sessionSettingsBtn").classList.toggle("u-hidden", !activeSession());
  renderSessions();
  renderHeader();
  syncDraftInput(); // Session-Wechsel: Entwurf der aktiven Session in den Composer laden
  refreshChat();
  applyComposerButtons();
}

async function bootstrap() {
  initSettings();
  initModels();
  if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)
    document.documentElement.classList.add("dark");
  
  await loadSettings();
  await loadModels();
  await refreshSpeechAvailability();
  try {
    const meta = await api.get("/meta");
    if (meta?.app_name) {
      state.appName = meta.app_name;
      document.title = meta.app_name;
    }
  } catch {}
  await loadSessions();
  // server-side running generation (e.g. after reload) -> abort button instead of send
  setStreamingUI(!!activeSession()?.generating);
  if (state.sessions.length === 0) await newSession(true);
  // restore view from the URL path (e.g. after a 303 redirect from the
  // visit stack to /s/<id>) and set it as the current history entry
  const pathId = sessionIdFromPath(location.pathname);
  if (pathId && state.sessions.some((s) => s.id === pathId)) setActiveId(pathId);
  replaceView();
  setSideHidden(true);
  renderAll();
  // If a generation is still running server-side (e.g. after an app restart
  // or switch from another app): synchronize and poll immediately.
  await pollOnce();
}

function initEvents() {
  initConfirm();
  initSessionSettings();
  $("panelBtn").onclick = () => setSideHidden(!$("side").classList.contains("hidden"));
  initSidePanelHistory();
  $("burgerBtn").onclick = (e) => {
    e.stopPropagation();
    $("burgerMenu").classList.toggle("open");
  };
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#burgerWrap")) $("burgerMenu").classList.remove("open");
  });
  $("settingsBtn").onclick = () => {
    $("burgerMenu").classList.remove("open");
    openSettings("general");
  };
  $("llmSettingsBtn").onclick = () => {
    $("burgerMenu").classList.remove("open");
    openSettings("llm");
  };
  $("abortBtnSide").onclick = abortStream;
  $("sendBtn").onclick = () => send();
  // Send tap on the smartphone must not close the keyboard: the focus change to
  // the button (default action of mousedown) is suppressed, the input stays focused
  // and the keyboard stays open - click still fires. Only on touch devices, via setting
  // (keep_keyboard_open) abschaltbar.
  $("sendBtn").addEventListener("mousedown", (e) => {
    if (isMobileInput() && state.settings.keep_keyboard_open !== false) e.preventDefault();
  });
  $("attachBtn").onclick = () => $("fileInput").click();
  $("camBtn").onclick = () => $("camInput").click();
  $("fileInput").onchange = (e) => {
    addAttachments([...e.target.files]);
    e.target.value = "";
  };
  $("camInput").onchange = (e) => {
    addAttachments([...e.target.files]);
    e.target.value = "";
  };

  const input = $("input");
  initViewportSync(window, document);
  const mobile = isMobileInput();
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !mobile) {
      e.preventDefault();
      send();
    }
  });
  const fieldSizingSupported = !!(window.CSS && CSS.supports && CSS.supports("field-sizing", "content"));
  const updateInputOverflow = () => {
    input.style.overflowY = input.scrollHeight > input.clientHeight + 1 ? "auto" : "hidden";
  };
  const resizeInput = () => {
    if (fieldSizingSupported) return;
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 180) + "px";
  };
  const syncInputSize = () => {
    resizeInput();
    updateInputOverflow();
  };
  input.addEventListener("input", () => {
    saveDraft(state.activeId, input.value); // Entwurf pro Session persistieren
    syncInputSize();
  });
  window.addEventListener("resize", syncInputSize);
  syncInputSize();
  if (mobile) {
    $("composerWrap").addEventListener("pointerdown", () => setSideHidden(true));
    $("chat").addEventListener("pointerdown", () => setSideHidden(true));
  }

  $("micBtn").onclick = () => onMicClick(input);
  // Minimalism: tap on a bubble -> context menu with the toolbar actions
  // (long press/contextmenu stays native, see initBubbleMenu)
  initBubbleMenu();
  initBubbleSelectAll();
  initEditOverlay();

  document.addEventListener("leanchat:changed", renderAll);
  // Speech availability changed: show/hide microphone/speaker icons immediately
  document.addEventListener("leanchat:speech-availability", () => {
    applyComposerButtons();
    syncAllBubbleTts();
  });
  document.addEventListener("leanchat:session-selected", () => {
    // Close the panel only via class (no history.back(): that would race with the
    // pushView() below and reset the URL), then push the view.
    if (isMobileInput()) setSideHidden(true, false);
    pushView();
    pollOnce(); // offene Session evtl. generierend -> SSE + Poll (re)starten
  });
  initViewHistory();
  // Back from the background: fetch the server state immediately so that a
  // running generation (progress bar, new bubbles) is directly visible.
  const resync = () => {
    pollOnce();
    refreshSpeechAvailability(); // Voice-Companion evtl. inzwischen weg -> Symbole ausblenden
  };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) resync();
  });
  window.addEventListener("pageshow", resync);
  window.addEventListener("focus", resync);
}

initGlobalErrorHandling();
applyEmbedMode();
await initPartials();
initEvents();
bootstrap();
