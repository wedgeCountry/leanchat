"""Typed internal data structures (DB rows, user identity, message input).

As TypedDicts, so the existing dict access (``user["uid"]``) stays and mypy checks
keys and types. The boundary models (API requests/responses in app/models.py,
AppConfig in app/config.py) are Pydantic models with validation.
"""

from __future__ import annotations

from typing import Any, TypedDict


class UserIdentity(TypedDict):
    """Local single-user identity derived from the server secret (app/identity.py:single_user_identity)."""

    uid: str
    email: str
    username: str
    key: str
    legacy_key: str


class SessionRow(TypedDict):
    """A row from ``sessions`` (DB format)."""

    id: str
    name: str
    ts: int
    generating: bool


class MessageRow(TypedDict):
    """A row from ``messages`` (DB format, incl. session_id; ts = created_at in ms)."""

    id: int
    session_id: str
    role: str
    type: str
    text: str
    in_context: bool
    attachments: list[dict[str, Any]]
    ts: int


class _MessageInputBase(TypedDict):
    role: str


class MessageInput(_MessageInputBase, total=False):
    """New message for q_add_message (``role`` is required, the rest optional)."""

    type: str
    text: str
    in_context: bool
    attachments: list[dict[str, Any]]
    created_at: int


class SessionSettingRow(TypedDict):
    """A row from ``session_settings`` (DB format)."""

    session_id: str
    key: str
    value: str


class LlmModelRow(TypedDict):
    """A row from ``llm_models`` (DB format)."""

    id: int
    provider: str
    host: str
    port: str
    base: str
    api_key: str
    model: str


class AttachmentRow(TypedDict):
    """A row from ``attachments`` (DB format)."""

    id: int
    session_id: str
    name: str
    mime: str
    kind: str
    size: int
    content: str

