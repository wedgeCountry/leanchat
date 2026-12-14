"""Client for the external voice-companion server (STT/TTS).

The voice companion provides /health, POST /v1/stt (WAV file -> text),
POST /v1/tts (text -> WAV) and WS /v1/stt/stream (streaming STT with
partial/final events). This module encapsulates the HTTP/WS access;
VoiceServiceUnavailable is raised when the server is unreachable.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import WebSocket
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

HEALTH_TIMEOUT = httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=2.0)
VOICE_TIMEOUT = httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0)
VOICE_WS_OPEN_TIMEOUT = 5.0

ClientFactory = Callable[..., httpx.AsyncClient]
WsConnectFactory = Callable[..., Any]

NETWORK_ERRORS = (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError)
WS_NETWORK_ERRORS = (OSError, TimeoutError, WebSocketException)


class VoiceServiceUnavailable(Exception):
    """The voice-companion server is unreachable."""


class VoiceUpstreamError(Exception):
    """The voice companion answered with an HTTP error."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _auth_headers(api_key: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


async def check_voice_service(
    base_url: str,
    client_factory: ClientFactory | None = None,
    api_key: str | None = None,
) -> bool:
    """Liveness check: GET /health on the voice companion."""
    factory = client_factory or httpx.AsyncClient
    url = base_url.rstrip("/") + "/health"
    try:
        async with factory(timeout=HEALTH_TIMEOUT, headers=_auth_headers(api_key)) as client:
            res = await client.get(url)
    except NETWORK_ERRORS:
        return False
    return res.status_code == 200


async def check_voice_ready(
    base_url: str,
    client_factory: ClientFactory | None = None,
    api_key: str | None = None,
) -> dict[str, bool] | None:
    """Readiness check: GET /ready on the voice companion.

    Returns the per-component readiness ({"stt": ..., "tts": ..., "chat": ...});
    None when the companion does not know /ready (404, older version), so the
    caller can fall back to the liveness check. All-False on network errors.
    """
    factory = client_factory or httpx.AsyncClient
    url = base_url.rstrip("/") + "/ready"
    try:
        async with factory(timeout=HEALTH_TIMEOUT, headers=_auth_headers(api_key)) as client:
            res = await client.get(url)
    except NETWORK_ERRORS:
        return {"stt": False, "tts": False, "chat": False}
    if res.status_code == 404:
        return None
    if res.status_code != 200:
        return {"stt": False, "tts": False, "chat": False}
    data: dict[str, bool] = res.json()
    return {k: bool(data.get(k)) for k in ("stt", "tts", "chat")}


async def transcribe_speech(
    base_url: str,
    audio: bytes,
    filename: str,
    content_type: str,
    language: str | None = None,
    client_factory: ClientFactory | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """POST /v1/stt: WAV-Audio -> {"text": ..., "language": ...}."""
    factory = client_factory or httpx.AsyncClient
    url = base_url.rstrip("/") + "/v1/stt"
    files = {"file": (filename, audio, content_type or "application/octet-stream")}
    params = {"language": language} if language else None
    try:
        async with factory(timeout=VOICE_TIMEOUT, headers=_auth_headers(api_key)) as client:
            res = await client.post(url, files=files, params=params)
    except NETWORK_ERRORS as e:
        raise VoiceServiceUnavailable(str(e)) from e
    if res.status_code >= 400:
        raise VoiceUpstreamError(res.status_code, res.text[:300])
    result: dict[str, Any] = res.json()
    return result


async def synthesize_speech(
    base_url: str,
    text: str,
    language: str | None = None,
    voice: str | None = None,
    client_factory: ClientFactory | None = None,
    api_key: str | None = None,
) -> tuple[bytes, str]:
    """POST /v1/tts: Text -> (WAV-Bytes, Content-Type)."""
    factory = client_factory or httpx.AsyncClient
    url = base_url.rstrip("/") + "/v1/tts"
    payload: dict[str, Any] = {"text": text}
    if language:
        payload["language"] = language
    if voice:
        payload["voice"] = voice
    try:
        async with factory(timeout=VOICE_TIMEOUT, headers=_auth_headers(api_key)) as client:
            res = await client.post(url, json=payload)
    except NETWORK_ERRORS as e:
        raise VoiceServiceUnavailable(str(e)) from e
    if res.status_code >= 400:
        raise VoiceUpstreamError(res.status_code, res.text[:300])
    return res.content, res.headers.get("content-type", "audio/wav")


def stt_stream_uri(base_url: str, language: str | None = None) -> str:
    """WS URL of the streaming STT endpoint (http(s) -> ws(s))."""
    base = base_url.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    uri = base + "/v1/stt/stream"
    if language:
        uri += "?language=" + quote(language, safe="")
    return uri


async def _client_to_upstream(client: WebSocket, upstream: ClientConnection) -> None:
    """Forwards PCM16/control frames from the browser to the voice companion."""
    while True:
        msg = await client.receive()
        if msg["type"] == "websocket.disconnect":
            break
        data = msg.get("bytes")
        if data is not None:
            await upstream.send(data)
            continue
        text = msg.get("text")
        if text is not None:
            await upstream.send(text)
    with contextlib.suppress(Exception):
        await upstream.close()


async def stream_stt(
    base_url: str,
    client: WebSocket,
    language: str | None = None,
    connect: WsConnectFactory | None = None,
    api_key: str | None = None,
) -> None:
    """Proxy for WS /v1/stt/stream: PCM16 chunks to the server, JSON events back.

    Ends as soon as the upstream connection ends (after the done event) or the
    client disconnects. Raises VoiceServiceUnavailable if the voice companion
    is unreachable.
    """
    factory = connect or ws_connect
    try:
        async with factory(
            stt_stream_uri(base_url, language),
            open_timeout=VOICE_WS_OPEN_TIMEOUT,
            close_timeout=1,
            additional_headers=_auth_headers(api_key),
        ) as upstream:
            pump = asyncio.create_task(_client_to_upstream(client, upstream))
            try:
                async for message in upstream:
                    if isinstance(message, bytes):
                        await client.send_bytes(message)
                    else:
                        await client.send_text(message)
            finally:
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)
    except WS_NETWORK_ERRORS as e:
        raise VoiceServiceUnavailable(str(e)) from e
