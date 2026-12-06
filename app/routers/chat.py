from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from ..config import AppConfig
from ..deps import get_config, get_current_user, get_message_service, get_store
from ..models import ChatAbortRequest, ChatRequest
from ..services.chat import MessageService
from ..services.context import build_llm_context
from ..services.settings import BOOL_SETTINGS, resolve_llm_connection, resolve_system_prompt, stored_bool
from ..services.sse import sse_event
from ..services.ssrf import validate_llm_base_url
from ..services.store import SessionNotFound, UserStoreProtocol
from ..types import UserIdentity

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("", status_code=202)
async def chat(
    req: ChatRequest,
    user: UserIdentity = Depends(get_current_user),
    store: UserStoreProtocol = Depends(get_store),
    service: MessageService = Depends(get_message_service),
    config: AppConfig = Depends(get_config),
) -> dict[str, str]:
    """Starts a server-side generation as a background task in the MessageService.

    The LLM stream is read into the in-memory state of the service (SSE source for
    the client, see GET /stream/{sid}) and persisted block-wise in the per-user DB;
    the client additionally polls ``GET /api/sessions/{id}``.
    """
    ctx = await store.load_chat_context(user, req.session_id)
    if ctx is None:
        raise SessionNotFound(req.session_id)
    # Effektive LLM-Verbindung: Session-model_id > default_model_id (Tile) > Server-Defaults
    conn = resolve_llm_connection(ctx.session_settings, ctx.user_settings, ctx.llm_models, config)
    base_url = conn.base_url
    try:
        # DNS lookup in validate_llm_base_url is blocking -> not on the event loop
        await asyncio.to_thread(validate_llm_base_url, base_url, config.allow_private_llm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    api_key = conn.api_key
    flags = {key: stored_bool(ctx.user_settings, key) for key in BOOL_SETTINGS}
    # Effective system prompt: a non-empty session prompt wins, else the global settings prompt
    system_prompt = resolve_system_prompt(ctx.session_settings, ctx.user_settings)
    # Build the chat history server-side from the DB (valid format incl. tool calls),
    # do not take it from the client request
    llm_ctx = build_llm_context([m.model_dump() for m in ctx.messages], system_prompt=system_prompt, attachments_by_id=ctx.attachments)
    payload = {
        "model": conn.model,
        "stream": True,
        "messages": llm_ctx.compile(),
    }
    # Set the generating flag atomically under the session lock (TOCTOU-free); a stale
    # flag after a server restart is healed in the service
    status = await service.start_generation(user, req.session_id, base_url, api_key, payload, flags, read_timeout_s=config.llm_read_timeout_s or None)
    if status == "missing":
        raise SessionNotFound(req.session_id)
    if status == "busy":
        raise HTTPException(status_code=409, detail="Es laeuft bereits eine Generierung fuer diese Session")
    return {"status": "started"}


@router.get("/stream/{sid}")
async def chat_stream(
    sid: str,
    user: UserIdentity = Depends(get_current_user),
    store: UserStoreProtocol = Depends(get_store),
    service: MessageService = Depends(get_message_service),
) -> StreamingResponse:
    """SSE stream of live data from the in-memory state of the MessageService.

    Events: ``state`` (versioned: seq + full message list incl. live messages with
    id=null), ``done`` (generation finished), ``idle`` (session not hot / no running
    generation - client reads the state via GET /api/sessions/{sid}).
    """
    if not await store.session_exists(user, sid):
        raise SessionNotFound(sid)

    async def events() -> AsyncIterator[str]:
        async for ev in service.stream(user, sid):
            yield sse_event(ev)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/abort")
async def abort(
    req: ChatAbortRequest,
    user: UserIdentity = Depends(get_current_user),
    store: UserStoreProtocol = Depends(get_store),
    service: MessageService = Depends(get_message_service),
) -> dict[str, str]:
    if not await store.session_exists(user, req.session_id):
        raise HTTPException(status_code=404, detail="Session nicht gefunden")
    service.request_abort(user, req.session_id)
    # Without a running task, generating is stale (e.g. server restart mid-generation):
    # abort resets the flag, otherwise the client polls forever. With a running task the
    # task's final flush sets the flag.
    await store.clear_generating_if_idle(user, req.session_id, service.is_running(user, req.session_id))
    service.forget_abort_if_idle(user, req.session_id)
    return {"status": "aborted"}
