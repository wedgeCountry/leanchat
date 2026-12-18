"""Voice endpoints of LeanChat: mounted from the optional speak-web wheel
(speak_web.bridge.create_bridge_router) under /api/voice. Upstream speak server
is mocked."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

try:
    import speak_web.bridge  # noqa: F401

    HAS_SPEAK_WEB = True
except ImportError:
    HAS_SPEAK_WEB = False

needs_speak_web = pytest.mark.skipif(not HAS_SPEAK_WEB, reason="speak-web wheel not installed")

RealAsyncClient = httpx.AsyncClient

WAV_BYTES = b"RIFF" + b"\x00" * 40


def _mock_upstream_http(monkeypatch, handler):
    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("speak_web.bridge.httpx.AsyncClient", factory)


def _health_ready(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": "ok"})
    if request.url.path == "/ready":
        return httpx.Response(200, json={"status": "ready", "stt": True, "tts": True, "chat": True})
    if request.url.path == "/v1/stt":
        return httpx.Response(200, json={"text": "hallo welt", "language": "de"})
    if request.url.path == "/v1/tts":
        return httpx.Response(200, content=b"RIFF" + b"\x00" * 100, headers={"content-type": "audio/wav"})
    return httpx.Response(404, json={"detail": "nope"})


class _FakeUpstream:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data)

    async def close(self):
        pass

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        while True:
            if any(isinstance(m, str) and json.loads(m).get("type") == "end" for m in self.sent):
                yield json.dumps({"type": "partial", "text": "hal"})
                yield json.dumps({"type": "final", "text": "hallo welt", "language": "de"})
                yield json.dumps({"type": "done"})
                return
            await asyncio.sleep(0.01)


class _FakeConnect:
    def __init__(self):
        self.upstream = _FakeUpstream()

    def __call__(self, uri, **kwargs):
        return self

    async def __aenter__(self):
        return self.upstream

    async def __aexit__(self, *args):
        return False


@needs_speak_web
def test_status_reports_upstream_readiness(client, monkeypatch):
    _mock_upstream_http(monkeypatch, _health_ready)
    resp = client.get("/api/voice/status")
    assert resp.status_code == 200
    assert resp.json() == {"available": True, "stt": True, "tts": True, "chat": True}


@needs_speak_web
def test_stt_and_tts_forwarded(client, monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return _health_ready(request)

    _mock_upstream_http(monkeypatch, handler)
    r = client.post("/api/voice/stt", files={"file": ("a.wav", WAV_BYTES, "audio/wav")})
    assert r.status_code == 200 and r.json()["text"] == "hallo welt"
    r = client.post("/api/voice/tts", json={"text": "hallo"})
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert any(u.endswith("/v1/stt") for u in seen) and any(u.endswith("/v1/tts") for u in seen)


@needs_speak_web
def test_voice_test_validation(client, monkeypatch):
    _mock_upstream_http(monkeypatch, _health_ready)
    assert client.post("/api/voice/test", json={"host": "http://x", "port": ""}).status_code == 422
    assert client.post("/api/voice/test", json={"host": "h", "port": "abc"}).status_code == 422
    r = client.post("/api/voice/test", json={"host": "127.0.0.1", "port": "8000"})
    assert r.status_code == 200 and r.json()["available"] is True


@needs_speak_web
def test_stt_stream_relays_events(client, monkeypatch):
    _mock_upstream_http(monkeypatch, _health_ready)
    fake = _FakeConnect()
    monkeypatch.setattr("speak_web.bridge.websockets.connect", fake)
    with client.websocket_connect("/api/voice/stt/stream") as ws:
        ws.send_bytes(b"\x00\x01" * 1600)
        ws.send_text(json.dumps({"type": "end"}))
        events = []
        while True:
            ev = ws.receive_json()
            events.append(ev)
            if ev["type"] == "done":
                break
    assert [e["type"] for e in events] == ["partial", "final", "done"]
    assert events[1]["text"] == "hallo welt"


def test_wheel_absent_falls_back_to_unavailable_status(monkeypatch):
    """Without the speak-web wheel the router still serves /status as unavailable."""
    import app.routers.voice as voice_module

    monkeypatch.setitem(sys.modules, "speak_web", None)
    monkeypatch.setitem(sys.modules, "speak_web.bridge", None)
    try:
        importlib.reload(voice_module)
        assert getattr(voice_module, "create_bridge_router", "missing") is None
        app = FastAPI()
        app.include_router(voice_module.router)
        resp = TestClient(app).get("/api/voice/status")
        assert resp.status_code == 200
        assert resp.json() == {"available": False, "stt": False, "tts": False, "chat": False}
    finally:
        monkeypatch.undo()
        importlib.reload(voice_module)
