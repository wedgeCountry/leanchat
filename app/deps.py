from __future__ import annotations

from fastapi import Request, WebSocket

from .config import AppConfig
from .services.chat import MessageService
from .services.store import UserStoreProtocol
from .types import UserIdentity


def get_config(request: Request) -> AppConfig:
    config: AppConfig = request.app.state.config
    return config


def get_store(request: Request) -> UserStoreProtocol:
    store: UserStoreProtocol = request.app.state.store
    return store


def get_message_service(request: Request) -> MessageService:
    service: MessageService = request.app.state.message_service
    return service


def get_current_user(request: Request) -> UserIdentity:
    """The one local user identity (no login, see app/identity.py)."""
    user: UserIdentity = request.app.state.user
    return user


def get_current_user_ws(ws: WebSocket) -> UserIdentity:
    """Like get_current_user, but for WebSocket routes."""
    user: UserIdentity = ws.app.state.user
    return user
