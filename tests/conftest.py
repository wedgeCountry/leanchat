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


@pytest.fixture()
def stalled_sse_server():
    """Realer Loopback-Server, der nach einem SSE-Chunk haengt (Verbindung offen, keine
    weiteren Bytes) - simuliert einen haengenden LLM-Upstream-Read. Liefert den Port."""
    import socket
    import threading
    import time

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    srv.settimeout(0.2)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                conn.settimeout(5)
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n\r\n")
                conn.sendall(b'data: {"choices":[{"delta":{"content":"Teil A "}}]}\n\n')
                while not stop.is_set():
                    time.sleep(0.05)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    threading.Thread(target=serve, daemon=True).start()
    yield port
    stop.set()
    srv.close()
