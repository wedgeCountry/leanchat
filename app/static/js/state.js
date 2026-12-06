import { defaultBoolSettings } from "./settingsKeys.js";

const _ss = typeof sessionStorage !== "undefined" ? sessionStorage : null;

export const state = {
  appName: "LeanChat",
  sessions: [],
  activeId: _ss?.getItem("leanchat.active") || null,
  // Cached history of the active session (belonging to messagesSid); mutations are
  // adopted locally from the endpoint responses, poll/fetch remains the source of truth
  messages: [],
  messagesSid: null,
  // Session settings of the active session (only the known keys, see settingsKeys.js)
  sessionSettings: {},
  // LLM model tiles (GET /api/settings/models, without api_key); default_model_id in settings
  llmModels: [],
  settings: {
    default_model_id: "",
    system_prompt: "",
    theme: "light",
    speech_mode: "server",
    ...defaultBoolSettings(),
  },
  streaming: false,
  pendingAttachments: [],
  speech: { systemStt: false, systemTts: false, serverStt: null, serverTts: null },
};

export const activeSession = () => state.sessions.find((s) => s.id === state.activeId) || null;

// Server sends in_context (snake_case), the UI works with inContext (camelCase).
export function normalizeMessage(m) {
  return { ...m, inContext: m.in_context != null ? m.in_context : m.inContext !== false };
}

export const normalizeMessages = (msgs) => (msgs || []).map(normalizeMessage);

export function setActiveId(id) {
  state.activeId = id;
  if (!_ss) return;
  if (id) _ss.setItem("leanchat.active", id);
  else _ss.removeItem("leanchat.active");
}
