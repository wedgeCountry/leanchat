from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from app.services.voice import stt_stream_uri

RealAsyncClient = httpx.AsyncClient

WAV_BYTES = b"RIFF" + b"\x00" * 40


def _mock_voice(monkeypatch, handler):
    seen = {}

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["url"] = str(request.url)
        return handler(request)

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(wrapped))

    monkeypatch.setattr("app.services.voice.httpx.AsyncClient", factory)
    return seen


def _mock_voice_health_ready(monkeypatch, ready_body=None, ready_status=200):
    seen = {"urls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["urls"].append(str(request.url))
        if request.url.path == "/ready":
            return httpx.Response(ready_status, json=ready_body if ready_body is not None else {"status": "ready", "stt": True, "tts": True, "chat": True})
        return httpx.Response(200, json={"status": "ok"})

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.voice.httpx.AsyncClient", factory)
    return seen


def test_voice_status_available(client, auth_headers, monkeypatch):
    seen = _mock_voice_health_ready(monkeypatch)
    res = client.get("/api/voice/status", headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {"available": True, "stt": True, "tts": True}
    assert "http://127.0.0.1:8001/health" in seen["urls"]
    assert "http://127.0.0.1:8001/ready" in seen["urls"]


def test_voice_status_ready_reports_components(client, auth_headers, monkeypatch):
    _mock_voice_health_ready(monkeypatch, ready_body={"status": "ready", "stt": True, "tts": False, "chat": True})
    res = client.get("/api/voice/status", headers=auth_headers)
    assert res.json() == {"available": True, "stt": True, "tts": False}


def test_voice_status_ready_404_falls_back_to_health(client, auth_headers, monkeypatch):
    _mock_voice_health_ready(monkeypatch, ready_status=404)
    res = client.get("/api/voice/status", headers=auth_headers)
    assert res.json() == {"available": True, "stt": True, "tts": True}


def test_voice_status_unavailable_on_connect_error(client, auth_headers, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("Connection refused")

    _mock_voice(monkeypatch, handler)
    res = client.get("/api/voice/status", headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {"available": False, "stt": False, "tts": False}


def test_voice_status_unavailable_on_timeout(client, auth_headers, monkeypatch):
    def handler(request):
        raise httpx.TimeoutException("timeout")

    _mock_voice(monkeypatch, handler)
    res = client.get("/api/voice/status", headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["available"] is False


def test_voice_stt_forwards_audio_and_returns_text(client, auth_headers, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/stt"
        assert request.url.params.get("language") == "auto"
        assert b"file" in request.content
        assert WAV_BYTES[:4] in request.content
        return httpx.Response(200, json={"text": "Hallo Welt", "language": "de"})

    seen = _mock_voice(monkeypatch, handler)
    res = client.post(
        "/api/voice/stt?language=auto",
        files={"file": ("rec.wav", WAV_BYTES, "audio/wav")},
        headers=auth_headers,
    )
    assert res.status_code == 200
    assert res.json() == {"text": "Hallo Welt", "language": "de"}
    assert seen["method"] == "POST"


def test_voice_stt_unavailable_returns_503(client, auth_headers, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("Connection refused")

    _mock_voice(monkeypatch, handler)
    res = client.post(
        "/api/voice/stt",
        files={"file": ("rec.wav", WAV_BYTES, "audio/wav")},
        headers=auth_headers,
    )
    assert res.status_code == 503
    assert "nicht verfügbar" in res.json()["detail"]


def test_voice_stt_upstream_error_forwarded(client, auth_headers, monkeypatch):
    def handler(request):
        return httpx.Response(400, json={"detail": "bad wav"})

    _mock_voice(monkeypatch, handler)
    res = client.post(
        "/api/voice/stt",
        files={"file": ("rec.wav", WAV_BYTES, "audio/wav")},
        headers=auth_headers,
    )
    assert res.status_code == 400


def test_voice_tts_returns_wav(client, auth_headers, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/tts"
        body = json.loads(request.content)
        assert body == {"text": "Hallo Welt", "language": "de"}
        return httpx.Response(200, content=WAV_BYTES, headers={"content-type": "audio/wav"})

    _mock_voice(monkeypatch, handler)
    res = client.post("/api/voice/tts", json={"text": "Hallo Welt", "language": "de"}, headers=auth_headers)
    assert res.status_code == 200
    assert res.headers["content-type"] == "audio/wav"
    assert res.content == WAV_BYTES


def test_voice_tts_unavailable_returns_503(client, auth_headers, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("Connection refused")

    _mock_voice(monkeypatch, handler)
    res = client.post("/api/voice/tts", json={"text": "Hallo"}, headers=auth_headers)
    assert res.status_code == 503
    assert "nicht verfügbar" in res.json()["detail"]


def test_voice_tts_upstream_error_forwarded(client, auth_headers, monkeypatch):
    def handler(request):
        return httpx.Response(400, json={"detail": "unbekannte Stimme"})

    _mock_voice(monkeypatch, handler)
    res = client.post("/api/voice/tts", json={"text": "Hallo"}, headers=auth_headers)
    assert res.status_code == 400


def test_voice_tts_rejects_overlong_text(client, auth_headers):
    res = client.post("/api/voice/tts", json={"text": "x" * 5001}, headers=auth_headers)
    assert res.status_code == 422


def test_voice_stt_rejects_oversize_upload_413(client, auth_headers, app):
    app.state.config.max_upload_bytes = 4
    res = client.post(
        "/api/voice/stt",
        files={"file": ("rec.wav", b"RIFF" + b"\x00" * 40, "audio/wav")},
        headers=auth_headers,
    )
    assert res.status_code == 413


def test_stt_stream_uri_scheme_and_language():
    assert stt_stream_uri("http://127.0.0.1:8001") == "ws://127.0.0.1:8001/v1/stt/stream"
    assert stt_stream_uri("https://voice.example/", "de") == "wss://voice.example/v1/stt/stream?language=de"


class _FakeUpstream:
    """Replacement for the websockets client connection to the voice companion."""

    def __init__(self, messages):
        self._messages = messages
        self.sent = []
        self.closed = False
        self._end_seen = asyncio.Event()

    async def send(self, data):
        self.sent.append(data)
        if isinstance(data, str):
            try:
                if json.loads(data).get("type") == "end":
                    self._end_seen.set()
            except json.JSONDecodeError:
                pass

    async def close(self):
        self.closed = True

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for message in self._messages:
            # only deliver done once the end control frame has arrived
            if isinstance(message, str) and json.loads(message).get("type") == "done":
                await self._end_seen.wait()
            yield message


def _fake_connect(seen, messages):
    @asynccontextmanager
    async def factory(uri, **kwargs):
        seen["uri"] = uri
        upstream = _FakeUpstream(messages)
        seen["upstream"] = upstream
        yield upstream

    return factory


def test_voice_stt_stream_proxies_bidirectional(client, auth_headers, monkeypatch):
    seen = {}
    messages = [
        json.dumps({"type": "partial", "text": "Hal", "language": "de"}),
        json.dumps({"type": "final", "text": "Hallo Welt", "language": "de"}),
        json.dumps({"type": "done"}),
    ]
    monkeypatch.setattr("app.services.voice.ws_connect", _fake_connect(seen, messages))
    with client.websocket_connect("/api/voice/stt/stream?language=de") as ws:
        ws.send_bytes(b"\x01\x00" * 320)
        ws.send_text('{"type": "end"}')
        events = [ws.receive_json() for _ in range(3)]
    assert [e["type"] for e in events] == ["partial", "final", "done"]
    assert events[1]["text"] == "Hallo Welt"
    assert seen["uri"] == "ws://127.0.0.1:8001/v1/stt/stream?language=de"
    assert b"\x01\x00" * 320 in seen["upstream"].sent
    assert '{"type": "end"}' in seen["upstream"].sent


def test_voice_stt_stream_upstream_unavailable_sends_error(client, auth_headers, monkeypatch):
    def failing_connect(uri, **kwargs):
        raise OSError("Connection refused")

    monkeypatch.setattr("app.services.voice.ws_connect", failing_connect)
    with client.websocket_connect("/api/voice/stt/stream") as ws:
        event = ws.receive_json()
        assert event["type"] == "error"
        assert "nicht verf\u00fcgbar" in event["message"]
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 1011


def test_voice_api_key_forwarded_on_http(client, auth_headers, app, monkeypatch):
    app.state.config = app.state.config.model_copy(update={"voice_api_key": "speak-secret"})
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        kwargs.pop("timeout", None)
        kwargs.pop("headers", None)
        return RealAsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"text": "hi", "language": "de"})))

    monkeypatch.setattr("app.services.voice.httpx.AsyncClient", factory)
    res = client.post("/api/voice/stt", files={"file": ("a.wav", WAV_BYTES, "audio/wav")}, headers=auth_headers)
    assert res.status_code == 200
    assert captured["headers"] == {"Authorization": "Bearer speak-secret"}


def test_voice_api_key_forwarded_on_ws_stream(client, auth_headers, app, monkeypatch):
    app.state.config = app.state.config.model_copy(update={"voice_api_key": "speak-secret"})
    captured = {}

    @asynccontextmanager
    async def factory(uri, **kwargs):
        captured["uri"] = uri
        captured.update(kwargs)
        yield _FakeUpstream([json.dumps({"type": "done"})])

    monkeypatch.setattr("app.services.voice.ws_connect", factory)
    with client.websocket_connect("/api/voice/stt/stream", headers=auth_headers) as ws:
        ws.send_text('{"type": "end"}')
        assert ws.receive_json()["type"] == "done"
    assert captured["additional_headers"] == {"Authorization": "Bearer speak-secret"}
