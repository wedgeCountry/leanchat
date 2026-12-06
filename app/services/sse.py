"""SSE parsing and serialization (the only place with ``data:`` logic, see AGENTS.md rule 4).

``parse_sse_data``/``parse_sse_buffer`` are the parsing primitives, ``SseParser``
keeps the buffer state while streaming, ``sse_event`` serializes outgoing events.
The LLM stream is deliberately not filtered (display settings act client-side),
so all blocks get persisted.
"""

from __future__ import annotations

import json
from typing import Any


def sse_event(payload: dict[str, Any]) -> str:
    """Serialize one SSE event (the only place building the outgoing ``data:`` wire format)."""
    return f"data: {json.dumps(payload, separators=(',', ':'))}\n\n"


def parse_sse_data(data: str) -> dict[str, Any] | None:
    """Parses a single SSE data payload; ``[DONE]`` and invalid JSON -> None."""
    if data == "[DONE]":
        return None
    try:
        event: dict[str, Any] = json.loads(data)
        return event
    except json.JSONDecodeError:
        return None


def parse_sse_buffer(buf: str) -> tuple[list[dict[str, Any]], str]:
    """Splits an SSE buffer into complete events and the incomplete remainder."""
    events: list[dict[str, Any]] = []
    lines = buf.split("\n")
    rest = lines.pop()
    for line in lines:
        t = line.strip()
        if not t.startswith("data:"):
            continue
        event = parse_sse_data(t[len("data:"):].strip())
        if event is not None:
            events.append(event)
    return events, rest


class SseParser:
    """Stateful SSE parser: ``feed`` takes text chunks and returns complete events."""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        self._buf += chunk
        events, self._buf = parse_sse_buffer(self._buf)
        return events



