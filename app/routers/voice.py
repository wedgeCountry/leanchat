"""Voice endpoints for LeanChat, mounted from the optional ``speak-web`` wheel.

If the wheel is installed (``pip install -e ".[speak]"``), the bridge router
``speak_web.bridge.create_bridge_router`` is mounted under ``/api/voice`` with
LeanChat's single-user auth and the server config's voice companion — the
endpoints and paths stay exactly as before (``/api/voice/status``, ``/stt``,
``/tts``, ``/stt/stream``, ``/test``).

If the wheel is not installed, only ``GET /api/voice/status`` reports
``available: false`` and the frontend falls back to system speech
(SpeechRecognition / speechSynthesis).
"""
from __future__ import annotations

from typing import cast

from fastapi import APIRouter, HTTPException, Request, WebSocket

from ..config import AppConfig
from ..deps import get_config, get_current_user, get_current_user_ws

try:
    from speak_web.bridge import create_bridge_router
except ImportError:  # speak-web wheel not installed -> system speech only
    create_bridge_router = None

router = APIRouter(prefix="/api/voice", tags=["voice"])


def _config_of(scope: Request | WebSocket) -> AppConfig:
    if isinstance(scope, WebSocket):
        return cast(AppConfig, scope.app.state.config)
    return get_config(scope)


def _voice_target(scope: Request | WebSocket) -> tuple[str, str | None]:
    """Voice companion from the server config (base URL, api key)."""
    config = _config_of(scope)
    return config.voice_base, config.voice_api_key or None


async def _ws_guard(ws: WebSocket) -> bool:
    try:
        get_current_user_ws(ws)
        return True
    except HTTPException:
        return False


def _client_key(scope: Request | WebSocket) -> str:
    if isinstance(scope, WebSocket):
        return get_current_user_ws(scope)["uid"]
    return get_current_user(scope)["uid"]


if create_bridge_router is not None:
    router = create_bridge_router(
        _voice_target,
        prefix="/api/voice",
        auth=get_current_user,
        ws_guard=_ws_guard,
        get_client_key=_client_key,
    )
else:

    @router.get("/status")
    async def voice_status() -> dict[str, bool]:
        return {"available": False, "stt": False, "tts": False, "chat": False}
