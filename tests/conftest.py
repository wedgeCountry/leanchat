from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import AppConfig
from app.main import create_app


@pytest.fixture()
def config(tmp_path):
    """App-Config komplett ueber das Objekt gesteuert - keine Systemvariablen noetig."""
    data = tmp_path / "data"
    return AppConfig(
        data_dir=data,
        secret="test-secret",
        users_dir=data / "users",
        default_llm_host="llm.test",
        default_llm_port="",
        default_api_key="test-api-key",
    )


@pytest.fixture()
def app(config):
    return create_app(config=config)


@pytest.fixture()
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth_headers(client):
    """Kein Login mehr noetig (Single-User) - leere Headers genuegen."""
    return {}
