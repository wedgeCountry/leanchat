"""Server-side file processing for attachments.

The client uploads the raw file (multipart form); here it is decided whether it is
a text file, decoded as UTF-8 (with an explicit truncation marker beyond the limit)
or prepared as a data URL (images). In the LLM request, attachment references
(``attachment_id`` in content parts) are expanded into the processed content parts.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from typing import Any, Protocol

from ..domain import Attachment

MAX_TEXT_CHARS = 100_000
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

UPLOAD_READ_CHUNK = 64 * 1024


class UploadTooLarge(ValueError):
    pass


class AsyncUploadReader(Protocol):
    """What read_upload_capped needs: an async read (e.g. fastapi.UploadFile)."""

    async def read(self, size: int = -1) -> bytes: ...


async def read_upload_capped(file: AsyncUploadReader, limit: int) -> bytes:
    """Byte cap while streaming, so a large body does not go entirely into RAM."""
    raw = bytearray()
    while True:
        chunk = await file.read(UPLOAD_READ_CHUNK)
        if not chunk:
            return bytes(raw)
        raw += chunk
        if len(raw) > limit:
            raise UploadTooLarge(f"Upload zu gross (Limit {limit} Bytes)")

TEXT_MIME_TYPES = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-yaml",
    "application/yaml",
}
TEXT_EXTENSIONS = {
    "txt", "md", "markdown", "json", "csv", "tsv", "log", "xml", "yaml", "yml",
    "py", "js", "mjs", "cjs", "ts", "html", "htm", "css", "ini", "cfg", "conf",
    "env", "c", "h", "cpp", "java", "go", "rs", "sh", "sql", "toml",
}


def is_text_file(name: str, mime: str) -> bool:
    t = (mime or "").lower()
    if t.startswith("image/"):
        return False
    if t.startswith("text/"):
        return True
    if t in TEXT_MIME_TYPES or t.endswith("+json") or t.endswith("+xml"):
        return True
    if not t and "." in name:
        return name.rsplit(".", 1)[1].lower() in TEXT_EXTENSIONS
    return False


def process_upload(name: str, mime: str, raw: bytes, max_bytes: int = MAX_UPLOAD_BYTES) -> Attachment:
    """Prepares an uploaded file for storage and the LLM request."""
    mime = (mime or "").lower() or "application/octet-stream"
    if len(raw) > max_bytes:
        raise UploadTooLarge(f"Datei zu gross ({len(raw)} Bytes, Limit {max_bytes})")
    if mime.startswith("image/"):
        data_url = "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))
        return Attachment(name=name, mime=mime, kind="image", size=len(raw), content=data_url)
    if is_text_file(name, mime):
        text = raw.decode("utf-8", errors="replace")
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "\n[… gekürzt: Datei zu lang für Inline-Übertragung]"
        return Attachment(name=name, mime=mime, kind="text", size=len(raw), content=text)
    return Attachment(
        name=name,
        mime=mime,
        kind="binary",
        size=len(raw),
        content=f"(Binärdatei, {len(raw)} Bytes – wird nicht als Text übertragen)",
    )


def _attachment_part(att: Attachment) -> dict[str, Any]:
    if att.kind == "image":
        return {"type": "image_url", "image_url": {"url": att.content}}
    return {"type": "text", "text": f"[Datei: {att.name}]\n{att.content}"}


def expand_attachment_parts(
    messages: list[dict[str, Any]],
    attachments_by_id: Mapping[int, Attachment],
) -> list[dict[str, Any]]:
    """Replaces content parts with ``attachment_id`` with the server-side processed parts.

    Purely textual content lists are merged into a single string: some LLM servers
    require ``content`` as a string and otherwise answer HTTP 422. Only with image
    parts the list form (image_url) is kept.
    """
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            continue
        expanded = []
        for part in content:
            aid = part.get("attachment_id") if isinstance(part, dict) else None
            try:
                aid_int = int(aid) if aid is not None else None
            except (TypeError, ValueError):
                aid_int = None
            if aid_int is not None and aid_int in attachments_by_id:
                expanded.append(_attachment_part(attachments_by_id[aid_int]))
            else:
                expanded.append(part)
        if expanded and all(isinstance(p, dict) and p.get("type") == "text" for p in expanded):
            m["content"] = "\n\n".join(str(p["text"]) for p in expanded)
        else:
            m["content"] = expanded
    return messages
