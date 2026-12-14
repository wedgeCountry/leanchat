from __future__ import annotations

import contextlib
from typing import Any

from fastapi import APIRouter, Depends, File, UploadFile, WebSocket
from fastapi.responses import Response

from ..config import AppConfig
from ..deps import get_config, get_current_user, get_current_user_ws
from ..models import VoiceTTSRequest
from ..services.files import read_upload_capped
from ..types import UserIdentity
from ..services.voice import (
    VoiceServiceUnavailable,
    check_voice_ready,
    check_voice_service,
    stream_stt,
    synthesize_speech,
    transcribe_speech,
)

router = APIRouter(prefix="/api/voice", tags=["voice"])


@router.get("/status")
async def voice_status(
    user: UserIdentity = Depends(get_current_user),
    config: AppConfig = Depends(get_config),
) -> dict[str, bool]:
    """Liveness (/health) + per-component readiness (/ready) of the voice companion.

    Older companions without /ready fall back to the liveness result.
    """
    key = config.voice_api_key or None
    available = await check_voice_service(config.voice_base, api_key=key)
    ready = await check_voice_ready(config.voice_base, api_key=key)
    if ready is None or ready is False:
        ready = {"stt": available, "tts": available, "chat": available}
    return {"available": available, "stt": ready["stt"], "tts": ready["tts"]}


@router.post("/stt")
async def voice_stt(
    file: UploadFile = File(...),
    language: str | None = None,
    user: UserIdentity = Depends(get_current_user),
    config: AppConfig = Depends(get_config),
) -> dict[str, Any]:
    # UploadTooLarge/VoiceServiceUnavailable/VoiceUpstreamError are mapped centrally in app/main.py
    data = await read_upload_capped(file, config.max_upload_bytes)
    return await transcribe_speech(
        config.voice_base,
        data,
        file.filename or "audio.wav",
        file.content_type or "audio/wav",
        language,
        api_key=config.voice_api_key or None,
    )


@router.post("/tts")
async def voice_tts(
    req: VoiceTTSRequest,
    user: UserIdentity = Depends(get_current_user),
    config: AppConfig = Depends(get_config),
) -> Response:
    content, content_type = await synthesize_speech(
        config.voice_base, req.text, req.language, req.voice, api_key=config.voice_api_key or None
    )
    return Response(content=content, media_type=content_type)


@router.websocket("/stt/stream")
async def voice_stt_stream(ws: WebSocket, language: str | None = None) -> None:
    """WS proxy to /v1/stt/stream of the voice companion: streaming STT with
    partial/final events, so the composer is written live."""
    get_current_user_ws(ws)
    await ws.accept()
    config: AppConfig = ws.app.state.config
    try:
        await stream_stt(config.voice_base, ws, language, api_key=config.voice_api_key or None)
    except VoiceServiceUnavailable:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "message": "Sprachdienst nicht verf\u00fcgbar"})
            await ws.close(code=1011)
    finally:
        with contextlib.suppress(Exception):
            await ws.close()
