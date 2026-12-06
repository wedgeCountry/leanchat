from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import AppConfig, bootstrap_env, load_config
from .db.database import Database
from .identity import single_user_identity
from .routers import chat, log, meta, models, sessions, settings, voice, visits
from .services.chat import MessageService
from .services.files import UploadTooLarge
from .services.store import AttachmentQuotaExceeded, LlmModelNotFound, MessageNotFound, SessionNotFound, SqliteUserStore
from .services.voice import VoiceServiceUnavailable, VoiceUpstreamError
from .visit_stack import VisitStackMiddleware, VisitStackStore

STATIC_DIR = Path(str(files("app") / "static"))

bootstrap_env()

CSP_APP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


def _framing_allowed(request: Request) -> bool:
    # ?embed=1 erlaubt Framing der App-Seiten (Einbettung per WebView/iframe);
    # /api/* bleibt immer DENY.
    if request.url.path.startswith("/api/"):
        return False
    return "embed" in parse_qs(request.url.query, keep_blank_values=True)


def create_app(
    config: AppConfig | None = None,
    data_dir: str | os.PathLike[str] | None = None,
    secret: str | None = None,
) -> FastAPI:
    cfg = config or load_config(data_dir=data_dir, secret=secret)
    cfg.save()
    app = FastAPI(title="LeanChat")
    app.state.config = cfg
    app.state.user = single_user_identity(cfg.secret)
    app.state.db = Database(cfg.data_dir, cfg.users_dir)
    app.state.store = SqliteUserStore(app.state.db)
    app.state.message_service = MessageService(app.state.store, hot_ttl_s=cfg.hot_session_ttl_s, sse_heartbeat_s=cfg.sse_heartbeat_s)
    app.state.visit_stacks = VisitStackStore(cfg.visit_stack_size)
    app.add_middleware(
        VisitStackMiddleware,
        non_page_prefixes=("/api", "/static", "/css", "/js", "/partials"),
    )

    # Domain-Exceptions zentral an der HTTP-Grenze mappen: Router und Services
    # werfen sie nur, die Status/Detail-Zuordnung lebt genau hier an einer Stelle.
    @app.exception_handler(SessionNotFound)
    async def _on_session_not_found(request: Request, exc: SessionNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Session nicht gefunden"}, status_code=404)

    @app.exception_handler(MessageNotFound)
    async def _on_message_not_found(request: Request, exc: MessageNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Nachricht nicht gefunden"}, status_code=404)

    @app.exception_handler(LlmModelNotFound)
    async def _on_llm_model_not_found(request: Request, exc: LlmModelNotFound) -> JSONResponse:
        return JSONResponse({"detail": "Modell nicht gefunden"}, status_code=404)

    @app.exception_handler(AttachmentQuotaExceeded)
    async def _on_quota_exceeded(request: Request, exc: AttachmentQuotaExceeded) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=413)

    @app.exception_handler(UploadTooLarge)
    async def _on_upload_too_large(request: Request, exc: UploadTooLarge) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=413)

    @app.exception_handler(VoiceServiceUnavailable)
    async def _on_voice_unavailable(request: Request, exc: VoiceServiceUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "Sprachdienst nicht verfügbar"}, status_code=503)

    @app.exception_handler(VoiceUpstreamError)
    async def _on_voice_upstream_error(request: Request, exc: VoiceUpstreamError) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @app.middleware("http")
    async def limit_request_size(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path.startswith("/api/"):
            length = request.headers.get("content-length")
            if length:
                try:
                    too_big = int(length) > cfg.max_request_bytes
                except ValueError:
                    return JSONResponse({"detail": "Ungueltiger Content-Length-Header"}, status_code=400)
                if too_big:
                    return JSONResponse(
                        {"detail": f"Request zu gross (Limit {cfg.max_request_bytes} Bytes)"}, status_code=413
                    )
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if _framing_allowed(request):
            # X-Frame-Options kennt kein Wildcard -> Header weglassen und statt-
            # dessen per CSP alle Ancestors erlauben
            if "X-Frame-Options" in response.headers:
                del response.headers["X-Frame-Options"]
            response.headers["Content-Security-Policy"] = CSP_APP.replace("frame-ancestors 'none'", "frame-ancestors *")
        else:
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers["Content-Security-Policy"] = CSP_APP
        if not request.url.path.startswith("/api/"):
            # Statische ES-Module duerfen nie aus dem Heuristik-Cache bedient
            # werden: nach einem Deploy muss der Browser revalidieren, sonst
            # mischt er alte/neue Module und das Linken des Modul-Graphen
            # schlaegt fehl (App startet nicht mehr).
            response.headers.setdefault("Cache-Control", "no-cache")
        if cfg.ssl_certfile:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response

    app.include_router(sessions.router)
    app.include_router(settings.router)
    app.include_router(models.router)
    app.include_router(chat.router)
    app.include_router(log.router)
    app.include_router(meta.router)
    app.include_router(voice.router)
    app.include_router(visits.router)

    @app.get("/", include_in_schema=False)
    def root() -> Response:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/s/{sid:path}", include_in_schema=False)
    def session_page(sid: str) -> Response:
        # SPA-Route: In-App-View einer Session als eigener Pfad (vor dem Static-Mount),
        # damit die Session-ID in der Browser-URL steht und serverseitig im Visit-Stack
        # landet. {sid:path} + immer index.html: auch ungueltige/leer IDs sollen per
        # Refresh die App laden ({"detail":"Not Found"}), nicht 404 — der Client faellt
        # auf die gespeicherte aktive Session zurueck.
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
    return app


app = create_app()
