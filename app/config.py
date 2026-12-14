from __future__ import annotations

import json
import os
import secrets
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"
ENV_EXAMPLE = REPO_ROOT / "env-example"

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

DEFAULT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_USER_STORAGE_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_REQUEST_BYTES = 25 * 1024 * 1024
DEFAULT_VISIT_STACK_SIZE = 20


def _parse_env_bool(value: str) -> bool:
    return value.lower() in ("1", "true", "yes", "on")


def _parse_env_path(value: str) -> Path | None:
    # env-example writes "=None" for unset paths; "None"/empty = not set
    v = value.strip()
    if not v or v.lower() == "none":
        return None
    return Path(v)


class AppConfig(BaseModel):
    """All global variables of the app (Pydantic model: types + constraints are
    validated on every creation, e.g. port 1-65535 and positive byte limits).

    Generated at program start from the environment variables (load_config) and stored
    as app-config file (JSON); tests can pass the object directly without
    touching system variables. Deliberately no BaseSettings: the environment is
    only read explicitly in load_config, so a passed config object is never
    overridden by environment variables.
    """

    model_config = ConfigDict(extra="forbid")

    data_dir: Path
    secret: str
    users_dir: Path
    default_llm_host: str = Field(default="127.0.0.1", min_length=1)
    default_llm_port: str = "1234"
    default_api_key: str = ""
    default_model: str = "gpt-4o-mini"
    app_name: str = Field(default="LeanChat", min_length=1)
    voice_base: str = Field(default="http://127.0.0.1:8001", min_length=1)
    # Bearer key for the voice companion (speak) when SPEAK_API_KEY is set there;
    # sent on every /api/voice/* upstream call, HTTP and WebSocket alike.
    # Deliberately NOT persisted (to_dict) - secrets stay in .env.
    voice_api_key: str = ""
    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8000, ge=1, le=65535)
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None
    app_config_path: Path | None = None
    allow_private_llm: bool = False
    max_upload_bytes: int = Field(default=DEFAULT_MAX_UPLOAD_BYTES, ge=1)
    max_user_storage_bytes: int = Field(default=DEFAULT_MAX_USER_STORAGE_BYTES, ge=1)
    max_request_bytes: int = Field(default=DEFAULT_MAX_REQUEST_BYTES, ge=1)
    hot_session_ttl_s: float = Field(default=300.0, ge=0)  # In-Memory-Session-State im MessageService
    sse_heartbeat_s: float = Field(default=15.0, ge=0)  # ping interval on the SSE stream (0 = off)
    llm_read_timeout_s: float = Field(default=300.0, ge=0)  # read timeout for the LLM upstream stream (0 = none)
    visit_stack_size: int = Field(default=DEFAULT_VISIT_STACK_SIZE, ge=1)  # page-visit stack per user/session

    @model_validator(mode="after")
    def _loopback_allows_private_llm(self) -> "AppConfig":
        # loopback bind = only locally reachable, so private LLM targets are ok
        if self.host in LOOPBACK_HOSTS:
            self.allow_private_llm = True
        return self

    def to_dict(self) -> dict[str, Any]:
        # secret and default_api_key are deliberately NOT persisted:
        # no secrets at rest in app_config.json (they live in .env/.secret).
        return {
            "data_dir": str(self.data_dir),
            "users_dir": str(self.users_dir),
            "default_llm_host": self.default_llm_host,
            "default_llm_port": self.default_llm_port,
            "default_model": self.default_model,
            "app_name": self.app_name,
            "voice_base": self.voice_base,
            "host": self.host,
            "port": self.port,
            "ssl_certfile": str(self.ssl_certfile) if self.ssl_certfile else None,
            "ssl_keyfile": str(self.ssl_keyfile) if self.ssl_keyfile else None,
            "app_config_path": str(self.app_config_path) if self.app_config_path else None,
            "allow_private_llm": self.allow_private_llm,
            "max_upload_bytes": self.max_upload_bytes,
            "max_user_storage_bytes": self.max_user_storage_bytes,
            "max_request_bytes": self.max_request_bytes,
            "hot_session_ttl_s": self.hot_session_ttl_s,
            "sse_heartbeat_s": self.sse_heartbeat_s,
            "llm_read_timeout_s": self.llm_read_timeout_s,
            "visit_stack_size": self.visit_stack_size,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        # str paths are coerced to Path by the model automatically
        kwargs = dict(data)
        kwargs.setdefault("secret", "")
        kwargs.setdefault("default_api_key", "")
        return cls(**kwargs)

    def config_file(self) -> Path:
        return self.app_config_path or self.data_dir / "app_config.json"

    def save(self, path: Path | None = None) -> Path:
        """Writes the app config as a JSON file (default: <data_dir>/app_config.json)."""
        target = Path(path) if path else self.config_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: Path) -> "AppConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


# AppConfig field <- (env variable, parser). Single source of truth for the env mapping;
# every env variable must be documented in env-example (AGENTS.md rule 14,
# checked by tests/test_config.py against env-example).
ENV_FIELD_SPEC: dict[str, tuple[str, Callable[[str], Any]]] = {
    "default_llm_host": ("LEANCHAT_LLM_HOST", str),
    "default_llm_port": ("LEANCHAT_LLM_PORT", str),
    "default_api_key": ("LEANCHAT_API_KEY", str),
    "default_model": ("LEANCHAT_MODEL", str),
    "app_name": ("LEANCHAT_APP_NAME", str),
    "voice_base": ("LEANCHAT_VOICE_BASE", str),
    "voice_api_key": ("LEANCHAT_VOICE_API_KEY", str),
    "host": ("LEANCHAT_HOST", str),
    "port": ("LEANCHAT_PORT", int),
    "ssl_certfile": ("LEANCHAT_SSL_CERTFILE", _parse_env_path),
    "ssl_keyfile": ("LEANCHAT_SSL_KEYFILE", _parse_env_path),
    "app_config_path": ("LEANCHAT_CONFIG_PATH", _parse_env_path),
    "allow_private_llm": ("LEANCHAT_ALLOW_PRIVATE_LLM", _parse_env_bool),
    "max_upload_bytes": ("LEANCHAT_MAX_UPLOAD_BYTES", int),
    "max_user_storage_bytes": ("LEANCHAT_MAX_USER_STORAGE_BYTES", int),
    "max_request_bytes": ("LEANCHAT_MAX_REQUEST_BYTES", int),
    "hot_session_ttl_s": ("LEANCHAT_HOT_SESSION_TTL_S", float),
    "sse_heartbeat_s": ("LEANCHAT_SSE_HEARTBEAT_S", float),
    "llm_read_timeout_s": ("LEANCHAT_LLM_READ_TIMEOUT_S", float),
    "visit_stack_size": ("LEANCHAT_VISIT_STACK_SIZE", int),
}


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_env_file(path: Path) -> dict[str, str]:
    """Loads a .env file into os.environ; existing variables win."""
    if not path.exists():
        return {}
    values = parse_env_text(path.read_text(encoding="utf-8"))
    for key, value in values.items():
        os.environ.setdefault(key, value)
    return values


def ensure_env_file(env_file: Path = ENV_FILE, example: Path = ENV_EXAMPLE) -> Path:
    """Creates the .env from env-example on first program start."""
    if not env_file.exists() and example.exists():
        shutil.copyfile(example, env_file)
    return env_file


def bootstrap_env() -> Path:
    """Program start: generate and load .env if needed."""
    env_file = ensure_env_file()
    load_env_file(env_file)
    return env_file


def _load_or_create_secret(path: Path) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    secret = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secret, encoding="utf-8")
    path.chmod(0o600)
    return secret


def load_config(
    data_dir: str | os.PathLike[str] | None = None,
    secret: str | None = None,
) -> AppConfig:
    data = Path(data_dir or os.environ.get("LEANCHAT_DATA_DIR", "data")).resolve()
    data.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "data_dir": data,
        "secret": secret or os.environ.get("LEANCHAT_SECRET") or _load_or_create_secret(data / ".secret"),
        "users_dir": Path(os.environ.get("LEANCHAT_USERS_DIR", str(data / "users"))).resolve(),
    }
    # Nicht gesetzte Env-Variablen fehlen im kwargs -> Pydantic-Default greift
    for field, (env_name, parse) in ENV_FIELD_SPEC.items():
        raw = os.environ.get(env_name)
        if raw is not None:
            kwargs[field] = parse(raw)
    return AppConfig(**kwargs)
