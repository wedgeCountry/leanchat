from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import AppConfig, ensure_env_file, load_config, load_env_file, parse_env_text
from app.main import create_app


def _make_config(tmp_path) -> AppConfig:
    data = tmp_path / "data"
    return AppConfig(
        data_dir=data,
        secret="cfg-secret",
        users_dir=data / "users",
        default_llm_host="llm.test",
        default_llm_port="",
        default_api_key="cfg-key",
        port=9001,
    )


def test_app_config_file_roundtrip(tmp_path):
    cfg = _make_config(tmp_path)
    path = cfg.save(tmp_path / "out" / "app_config.json")
    loaded = AppConfig.load(path)
    assert loaded.to_dict() == cfg.to_dict()
    assert loaded.data_dir == cfg.data_dir
    assert loaded.port == 9001


def test_app_config_file_never_contains_secrets(tmp_path):
    cfg = _make_config(tmp_path)
    path = cfg.save(tmp_path / "out" / "app_config.json")
    raw = path.read_text(encoding="utf-8")
    assert "cfg-secret" not in raw
    assert "cfg-key" not in raw
    assert "secret" not in AppConfig.load(path).to_dict()
    assert AppConfig.load(path).secret == ""


def test_create_app_generates_config_file_and_ignores_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_API_KEY", "env-key-wins-nicht")
    monkeypatch.setenv("LEANCHAT_MODEL", "env-model")
    cfg = _make_config(tmp_path)
    app = create_app(config=cfg)
    assert app.state.config.default_api_key == "cfg-key"
    assert app.state.config.default_model == "gpt-4o-mini"
    generated = cfg.data_dir / "app_config.json"
    assert generated.exists()
    assert "cfg-secret" not in generated.read_text(encoding="utf-8")


def test_parse_env_text_skips_comments_and_quotes():
    values = parse_env_text(
        "# Kommentar\n"
        "\n"
        "LEANCHAT_DATA_DIR=data\n"
        'LEANCHAT_SECRET="abc123"\n'
        "LEANCHAT_PORT=8000\n"
        "kein-schluessel\n"
    )
    assert values == {
        "LEANCHAT_DATA_DIR": "data",
        "LEANCHAT_SECRET": "abc123",
        "LEANCHAT_PORT": "8000",
    }


def test_load_env_file_does_not_override_existing(monkeypatch, tmp_path):
    monkeypatch.setenv("LEANCHAT_PORT", "9999")
    monkeypatch.delenv("LEANCHAT_MODEL", raising=False)
    env = tmp_path / ".env"
    env.write_text("LEANCHAT_PORT=8000\nLEANCHAT_MODEL=gpt-x\n")
    loaded = load_env_file(env)
    assert loaded["LEANCHAT_PORT"] == "8000"
    import os

    assert os.environ["LEANCHAT_PORT"] == "9999"
    assert os.environ["LEANCHAT_MODEL"] == "gpt-x"


def test_ensure_env_file_copies_example_once(tmp_path):
    example = tmp_path / "env-example"
    example.write_text("A=1\n")
    env = tmp_path / ".env"
    ensure_env_file(env, example)
    assert env.read_text() == "A=1\n"
    env.write_text("A=geaendert\n")
    ensure_env_file(env, example)
    assert env.read_text() == "A=geaendert\n"


def test_load_config_uses_env_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "cfg-secret")
    monkeypatch.setenv("LEANCHAT_USERS_DIR", str(tmp_path / "custom" / "users"))
    monkeypatch.setenv("LEANCHAT_PORT", "9001")
    config = load_config()
    assert config.data_dir == (tmp_path / "data").resolve()
    assert config.secret == "cfg-secret"
    assert config.users_dir == (tmp_path / "custom" / "users").resolve()
    assert config.port == 9001


def test_load_config_defaults_derive_users_dir_from_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "cfg-secret")
    monkeypatch.delenv("LEANCHAT_USERS_DIR", raising=False)
    config = load_config()
    assert config.users_dir == config.data_dir / "users"


def test_load_config_reads_app_name_from_env(tmp_path, monkeypatch):
    from app.config import load_config

    monkeypatch.setenv("LEANCHAT_APP_NAME", "MeinChat")
    cfg = load_config(data_dir=tmp_path / "data", secret="s")
    assert cfg.app_name == "MeinChat"
    assert cfg.to_dict()["app_name"] == "MeinChat"


def test_app_config_default_app_name(tmp_path):
    from app.config import AppConfig

    cfg = AppConfig(data_dir=tmp_path, secret="s", users_dir=tmp_path / "u")
    assert cfg.app_name == "LeanChat"


def test_load_config_reads_llm_host_port_from_env(tmp_path, monkeypatch):
    from app.config import load_config

    monkeypatch.setenv("LEANCHAT_LLM_HOST", "llm.example.com")
    monkeypatch.setenv("LEANCHAT_LLM_PORT", "8443")
    cfg = load_config(data_dir=tmp_path / "data", secret="s")
    assert cfg.default_llm_host == "llm.example.com"
    assert cfg.default_llm_port == "8443"
    assert cfg.to_dict()["default_llm_host"] == "llm.example.com"
    assert cfg.to_dict()["default_llm_port"] == "8443"


def test_load_config_reads_security_limits_and_ssrf_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "s")
    monkeypatch.setenv("LEANCHAT_HOST", "0.0.0.0")
    monkeypatch.setenv("LEANCHAT_ALLOW_PRIVATE_LLM", "1")
    monkeypatch.setenv("LEANCHAT_MAX_UPLOAD_BYTES", "1024")
    monkeypatch.setenv("LEANCHAT_MAX_USER_STORAGE_BYTES", "2048")
    monkeypatch.setenv("LEANCHAT_MAX_REQUEST_BYTES", "4096")
    cfg = load_config()
    assert cfg.allow_private_llm is True
    assert cfg.max_upload_bytes == 1024
    assert cfg.max_user_storage_bytes == 2048
    assert cfg.max_request_bytes == 4096
    assert cfg.to_dict()["max_upload_bytes"] == 1024  # Limits sind nicht geheim -> persistiert ok


def test_load_config_env_path_none_means_unset(tmp_path, monkeypatch):
    # env-example schreibt "=None" fuer optionale Pfade; das darf nicht als gesetzter Pfad gelten
    # (sonst waere z. B. ssl_certfile gesetzt -> Secure-Cookies auch ohne TLS)
    from app.config import load_config

    monkeypatch.setenv("LEANCHAT_SSL_CERTFILE", "None")
    monkeypatch.setenv("LEANCHAT_SSL_KEYFILE", "")
    monkeypatch.setenv("LEANCHAT_CONFIG_PATH", "none")
    cfg = load_config(data_dir=tmp_path / "data", secret="s")
    assert cfg.ssl_certfile is None
    assert cfg.ssl_keyfile is None
    assert cfg.app_config_path is None

    monkeypatch.setenv("LEANCHAT_SSL_CERTFILE", str(tmp_path / "cert.pem"))
    cfg = load_config(data_dir=tmp_path / "data", secret="s")
    assert cfg.ssl_certfile == tmp_path / "cert.pem"


def test_loopback_host_auto_enables_private_llm(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "s")
    monkeypatch.setenv("LEANCHAT_HOST", "127.0.0.1")
    monkeypatch.delenv("LEANCHAT_ALLOW_PRIVATE_LLM", raising=False)
    assert load_config().allow_private_llm is True


def test_public_host_blocks_private_llm_by_default_with_limit_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "s")
    monkeypatch.setenv("LEANCHAT_HOST", "0.0.0.0")
    monkeypatch.delenv("LEANCHAT_ALLOW_PRIVATE_LLM", raising=False)
    for var in ("LEANCHAT_MAX_UPLOAD_BYTES", "LEANCHAT_MAX_USER_STORAGE_BYTES", "LEANCHAT_MAX_REQUEST_BYTES"):
        monkeypatch.delenv(var, raising=False)
    cfg = load_config()
    assert cfg.allow_private_llm is False
    assert cfg.max_upload_bytes == 20 * 1024 * 1024
    assert cfg.max_user_storage_bytes == 512 * 1024 * 1024
    assert cfg.max_request_bytes == 25 * 1024 * 1024


def test_app_config_rejects_invalid_port(tmp_path):
    with pytest.raises(ValidationError):
        AppConfig(data_dir=tmp_path, secret="s", users_dir=tmp_path / "u", port=0)
    with pytest.raises(ValidationError):
        AppConfig(data_dir=tmp_path, secret="s", users_dir=tmp_path / "u", port=70000)


def test_app_config_rejects_non_positive_limits(tmp_path):
    with pytest.raises(ValidationError):
        AppConfig(data_dir=tmp_path, secret="s", users_dir=tmp_path / "u", max_upload_bytes=0)
    with pytest.raises(ValidationError):
        AppConfig(data_dir=tmp_path, secret="s", users_dir=tmp_path / "u", max_request_bytes=-1)


def test_app_config_from_dict_rejects_unknown_keys(tmp_path):
    with pytest.raises(ValidationError):
        AppConfig.from_dict({"data_dir": str(tmp_path), "secret": "s", "users_dir": "u", "typo_key": 1})


def test_load_config_reads_hot_session_ttl_and_validates_it(tmp_path, monkeypatch):
    monkeypatch.setenv("LEANCHAT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LEANCHAT_SECRET", "s")
    monkeypatch.setenv("LEANCHAT_HOT_SESSION_TTL_S", "12.5")
    cfg = load_config()
    assert cfg.hot_session_ttl_s == 12.5
    assert cfg.to_dict()["hot_session_ttl_s"] == 12.5
    monkeypatch.setenv("LEANCHAT_HOT_SESSION_TTL_S", "-1")
    with pytest.raises(ValidationError):
        load_config()


def test_every_env_variable_is_documented_in_env_example():
    # AGENTS.md Regel 14: ohne Eintrag in env-example existiert die Variable nicht
    # (Kommentarzeilen zaehlen als dokumentiert, dort stehen die Defaults).
    import re

    from app.config import ENV_EXAMPLE, ENV_FIELD_SPEC

    raw = ENV_EXAMPLE.read_text(encoding="utf-8")
    env_names = [env for _field, (env, _parse) in ENV_FIELD_SPEC.items()]
    env_names += ["LEANCHAT_DATA_DIR", "LEANCHAT_SECRET", "LEANCHAT_USERS_DIR"]
    for name in env_names:
        assert re.search(rf"^#?\s*{re.escape(name)}=", raw, flags=re.MULTILINE), f"{name} fehlt in env-example"
