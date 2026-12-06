"""Canonical domain models: a single source for Message/Session/Attachment, used by
the service memory (app/services/chat.py), SSE events, API responses
(app/models.py) and the row-mapping layer of the UserStore (app/services/store.py).

`id=None` marks a live message that is not persisted yet (ts=0 = open stream
block); persisted messages always have id and ts (ms).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AttachmentRef(BaseModel):
    """Reference to a server-side stored attachment (POST /api/sessions/{id}/attachments)."""

    # extra="allow": the client may still send "type" (MIME) along; passed through 1:1
    model_config = ConfigDict(extra="allow")

    id: int
    name: str = ""


MessageType = Literal["message", "toolcall", "reasoning", "toolresult"]
MessageRole = Literal["user", "assistant", "system"]


class Message(BaseModel):
    id: int | None = None  # None = live message (not yet persisted)
    role: MessageRole
    type: MessageType = "message"
    text: str = ""
    in_context: bool = True
    attachments: list[AttachmentRef] = Field(default_factory=list)
    ts: int = 0  # ms since epoch (created_at); 0 = open stream block


class Session(BaseModel):
    id: str
    name: str
    ts: int
    generating: bool = False


class Attachment(BaseModel):
    """Server-side prepared attachment (process_upload / DB row)."""

    id: int | None = None
    session_id: str = ""
    name: str
    mime: str
    kind: str
    size: int
    content: str = ""


class LlmModel(BaseModel):
    """An LLM model tile: connection data for a provider/model setup.

    ``api_key`` is a secret and must never end up in an API response (LlmModelOut).
    """

    id: int
    provider: str = ""
    host: str = ""
    port: str = ""
    base: str = ""
    api_key: str = ""
    model: str = ""


class LlmConnection(BaseModel):
    """Effective LLM connection for a chat request (from the selected tile or server defaults)."""

    base_url: str
    api_key: str
    model: str


class ChatContext(BaseModel):
    """Everything a chat request needs from the per-user DB (loaded in one DB open)."""

    session: Session
    user_settings: dict[str, str]
    session_settings: dict[str, str]
    llm_models: list[LlmModel]
    attachments: dict[int, Attachment]
    messages: list[Message]
