"""Setting keys (single source of truth) + defaults and conversion DB string <-> bool.

``BOOL_SETTINGS``/``STRING_SETTING_KEYS`` define the keys once; the API models
in app/models.py and the frontend (static/js/settingsKeys.js) are checked against them
(import-time assert below resp. test in tests/test_settings_api.py).
"""

from __future__ import annotations

from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel

from ..config import AppConfig
from ..domain import LlmConnection, LlmModel

BOOL_SETTINGS: dict[str, bool] = {
    "bubbles_deletable": False,
    "bubbles_checkable": True,
    "bubbles_speaker": True,
    "bubbles_minimal": True,
    "show_system_prompt": True,
    "show_tool_output": True,
    "show_reasoning": True,
    "show_file_button": False,
    "show_image_button": False,
    "keep_keyboard_open": True,
}

# LLM connection data no longer lives here as flat keys, but in the llm_models
# table (see LlmModel in app/domain.py); default_model_id points to the default tile
# (user_settings) that new sessions without their own model_id use.
STRING_SETTING_KEYS: tuple[str, ...] = ("default_model_id", "system_prompt", "theme", "speech_mode")
# system_prompt may be cleared with an empty string
CLEARABLE_WITH_EMPTY: frozenset[str] = frozenset({"system_prompt"})

# Session settings (per session, key/value in the session_settings table)
SESSION_SETTING_KEYS: tuple[str, ...] = ("system_prompt", "model_id")
# system_prompt/model_id may be cleared with an empty string (empty model_id = default tile)
SESSION_CLEARABLE_WITH_EMPTY: frozenset[str] = frozenset({"system_prompt", "model_id"})


def resolve_system_prompt(session_settings: dict[str, str], stored: dict[str, str]) -> str:
    """Effective system prompt: a non-empty session prompt wins, else the global settings prompt."""
    prompt = (session_settings.get("system_prompt") or "").strip()
    return prompt or (stored.get("system_prompt") or "")

def stored_bool(stored: dict[str, str], key: str) -> bool:
    default = "1" if BOOL_SETTINGS[key] else "0"
    value = stored.get(key, default)
    return value not in ("0", "false", "")


def to_db(value: bool) -> str:
    return "1" if value else "0"


SPEECH_MODES = ("system", "server", "none")
DEFAULT_SPEECH_MODE = "server"


def stored_speech_mode(stored: dict[str, str]) -> str:
    """Valid speech mode from the stored settings (default: server)."""
    value = stored.get("speech_mode")
    return value if value in SPEECH_MODES else DEFAULT_SPEECH_MODE


def base_from_host_port(host: str, port: str) -> str | None:
    """Computed base URL from host/port: http://<host>[:<port>]/v1."""
    host = (host or "").strip()
    if not host:
        return None
    port = (port or "").strip()
    return f"http://{host}{':' + port if port else ''}/v1"


def default_base_url(config: AppConfig) -> str:
    """Base URL from the server defaults (LEANCHAT_LLM_HOST/PORT)."""
    base = base_from_host_port(config.default_llm_host, config.default_llm_port)
    assert base is not None  # default_llm_host ist nicht leer (min_length=1)
    return base


def model_base_url(model: LlmModel, config: AppConfig) -> str:
    """Base URL of a tile: computed from host/port > stored base > server default."""
    return base_from_host_port(model.host, model.port) or model.base or default_base_url(config)


def resolve_llm_connection(
    session_settings: dict[str, str],
    user_settings: dict[str, str],
    models: list[LlmModel],
    config: AppConfig,
) -> LlmConnection:
    """Single source of truth for the effective LLM connection of a chat request.

    Priority: session model_id > user default_model_id > server defaults (without tile).
    Invalid/missing tile references fall back to the next level.
    """
    by_id = {m.id: m for m in models}
    for source, key in ((session_settings, "model_id"), (user_settings, "default_model_id")):
        raw = (source.get(key) or "").strip()
        if raw.isdigit():
            model = by_id.get(int(raw))
            if model is not None:
                return LlmConnection(
                    base_url=model_base_url(model, config),
                    api_key=model.api_key or config.default_api_key,
                    model=model.model or config.default_model,
                )
    return LlmConnection(base_url=default_base_url(config), api_key=config.default_api_key, model=config.default_model)


def _base_annotation(annotation: Any) -> Any:
    """Reduce a union (incl. ``X | None``) to the non-None part."""
    args = get_args(annotation)
    if args:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return non_none[0]
    return annotation


def _field_names(model: type[BaseModel], kind: type[Any]) -> set[str]:
    """Names of all model fields whose annotation is ``kind`` (for str incl. literal fields)."""
    names: set[str] = set()
    for name, info in model.model_fields.items():
        base = _base_annotation(info.annotation)
        if base is kind or (kind is str and get_origin(base) is Literal):
            names.add(name)
    return names


def _assert_api_models_match() -> None:
    """Import-time check: the API models in app/models.py must not deviate from the
    setting keys here (otherwise e.g. a new BOOL_SETTINGS entry would end up in the
    settings response that SettingsOut does not know, or would never be persisted)."""
    from ..models import SessionSettingsIn, SessionSettingsOut, SettingsIn, SettingsOut

    assert set(BOOL_SETTINGS) == _field_names(SettingsIn, bool), "SettingsIn: Bool-Felder != BOOL_SETTINGS"
    assert set(BOOL_SETTINGS) == _field_names(SettingsOut, bool), "SettingsOut: Bool-Felder != BOOL_SETTINGS"
    assert set(STRING_SETTING_KEYS) == _field_names(SettingsIn, str), "SettingsIn: String-Felder != STRING_SETTING_KEYS"
    assert _field_names(SettingsOut, str) == set(STRING_SETTING_KEYS), "SettingsOut: String-Felder != STRING_SETTING_KEYS"
    assert set(CLEARABLE_WITH_EMPTY) <= set(STRING_SETTING_KEYS), "CLEARABLE_WITH_EMPTY enthaelt unbekannte Keys"
    assert set(SESSION_SETTING_KEYS) == _field_names(SessionSettingsIn, str), "SessionSettingsIn: String-Felder != SESSION_SETTING_KEYS"
    # session_id is additionally in the response, so the client does not have to set it itself
    assert _field_names(SessionSettingsOut, str) == set(SESSION_SETTING_KEYS) | {"session_id"}, "SessionSettingsOut: String-Felder != SESSION_SETTING_KEYS + session_id"
    assert set(SESSION_CLEARABLE_WITH_EMPTY) <= set(SESSION_SETTING_KEYS), "SESSION_CLEARABLE_WITH_EMPTY enthaelt unbekannte Keys"


_assert_api_models_match()
