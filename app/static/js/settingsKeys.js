// Single source of truth in the frontend; must match BOOL_SETTINGS (app/services/settings.py).
export const BOOL_SETTING_KEYS = [
  "bubbles_deletable",
  "bubbles_checkable",
  "bubbles_speaker",
  "bubbles_minimal",
  "show_system_prompt",
  "show_tool_output",
  "show_reasoning",
  "show_file_button",
  "show_image_button",
  "keep_keyboard_open",
];

export const BOOL_SETTING_DEFAULTS = {
  bubbles_deletable: false,
  bubbles_checkable: true,
  bubbles_speaker: true,
  bubbles_minimal: true,
  show_system_prompt: true,
  show_tool_output: true,
  show_reasoning: true,
  show_file_button: false,
  show_image_button: false,
  keep_keyboard_open: true,
};

export function defaultBoolSettings() {
  return Object.fromEntries(BOOL_SETTING_KEYS.map((k) => [k, BOOL_SETTING_DEFAULTS[k]]));
}

// Single source of truth for session settings; must match SESSION_SETTING_KEYS (app/services/settings.py).
export const SESSION_SETTING_KEYS = ["system_prompt", "model_id"];
