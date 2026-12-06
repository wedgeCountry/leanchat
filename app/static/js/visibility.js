// Pure visibility logic of the bubbles based on the user settings (unit-testable).
export function isBubbleVisible(m, s) {
  // never show an empty system prompt bubble (empty prompt => no bubble)
  if (m.role === "system" && (s.show_system_prompt === false || !(m.text || "").trim())) return false;
  if (m.type === "reasoning" && s.show_reasoning === false) return false;
  if ((m.type === "toolcall" || m.type === "toolresult") && s.show_tool_output === false) return false;
  return true;
}

// System message from the session that is textually identical to the settings prompt:
// is not rendered additionally when the synthetic prompt bubble is already on top
export function isDuplicateSystemPrompt(m, sysPrompt) {
  return m.role === "system" && !!sysPrompt.trim() && (m.text || "").trim() === sysPrompt.trim();
}

export function isBubbleDeletable(s) {
  return s.bubbles_deletable !== false;
}

// Minimalism: bubble toolbar (icon row in the head) is hidden — on desktop
// shown on hover (CSS), on mobile devices via long press as context menu.
export function isToolbarMinimal(s) {
  return s.bubbles_minimal === true;
}

export function isBubbleCheckable(s) {
  return s.bubbles_checkable !== false;
}

export function isBubbleContextToggleable(m, s) {
  // Reasoning is never sent to the LLM -> no context checkbox there
  return m.type !== "reasoning" && isBubbleCheckable(s);
}

export function isBubbleSpeaker(s) {
  return s.bubbles_speaker !== false;
}

// Speech controls (microphone/speaker) visible? Mode "none" or an unavailable mode
// hides the respective control (kind: "stt" | "tts").
export function speechControlsVisible(mode, kind, speech) {
  if (mode === "none") return false;
  if (mode === "system") return kind === "stt" ? !!speech?.systemStt : !!speech?.systemTts;
  if (mode === "server") return kind === "stt" ? !!speech?.serverStt : !!speech?.serverTts;
  return false;
}
