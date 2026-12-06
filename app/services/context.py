"""Build the LLM context (chat history) from the session messages.

Uses ``app.models.LlmContext``: system prompt first, then the messages in order.
Tool calls are translated as an ``assistant`` message with ``tool_calls``, tool
results as paired ``tool`` messages - so the model can distinguish tool calls from
normal text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.models import LlmContext

from ..domain import Attachment
from .files import expand_attachment_parts


def _parse_toolcall(text: str) -> dict[str, str]:
    """Text of a toolcall message -> {"name", "arguments"} (JSON or ``name(args)``)."""
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("name"):
            args = data.get("arguments")
            if isinstance(args, (dict, list)):
                args = json.dumps(args)
            return {"name": str(data["name"]), "arguments": str(args or "{}")}
    except (json.JSONDecodeError, TypeError):
        pass
    t = (text or "").strip()
    if "(" in t and t.endswith(")"):
        name, args = t.split("(", 1)
        return {"name": name.strip() or "tool", "arguments": args[:-1].strip() or "{}"}
    return {"name": t or "tool", "arguments": "{}"}


def build_llm_context(
    messages: Sequence[Mapping[str, Any]],
    *,
    system_prompt: str = "",
    attachments_by_id: Mapping[int, Attachment] | None = None,
) -> LlmContext:
    """Session messages (DB format) -> LlmContext; ``compile()`` returns the wire messages."""
    ctx = LlmContext()
    # Do not send a whitespace-only prompt (the UI hides it too; otherwise 422 from the LLM server)
    prompt = (system_prompt or "").strip()
    if prompt:
        ctx.add_system_prompt(system_prompt)
    wire: list[dict[str, Any]] = []
    pending_calls: list[dict[str, Any]] = []  # buffered tool_calls of the current tool group
    pending_results: list[str] = []  # buffered tool_results of the current tool group
    tool_seq = 0

    def _flush_tool_group() -> None:
        # Only send complete pairs: all tool_calls of the group in ONE assistant
        # message (canonical form for parallel calls), directly followed by their
        # tool messages in the same order. A tool_call without tool_result (e.g.
        # result deselected via the context checkbox) would make the request invalid (422).
        # Two more 422 traps of strict servers are avoided: pure tool_call messages
        # send "content": "" (empty string instead of null/missing field) and the
        # tool_calls are merged into an immediately preceding assistant content
        # message instead of creating a second assistant message in a row.
        n = min(len(pending_calls), len(pending_results))
        if n:
            if wire and wire[-1]["role"] == "assistant":
                wire[-1].setdefault("tool_calls", []).extend(pending_calls[:n])
            else:
                wire.append({"role": "assistant", "content": "", "tool_calls": pending_calls[:n]})
            for call, text in zip(pending_calls[:n], pending_results[:n]):
                wire.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        pending_calls.clear()
        pending_results.clear()

    for m in messages or []:
        if m.get("in_context") is False:
            continue
        role = m.get("role", "user")
        mtype = m.get("type", "message")
        text = m.get("text") or ""
        mid = m.get("id")
        if mtype == "toolcall":
            fn = _parse_toolcall(text)
            tool_seq += 1
            tid = f"call_{mid}" if mid is not None else f"call_{tool_seq}"
            pending_calls.append({"id": tid, "type": "function", "function": {"name": fn["name"], "arguments": fn["arguments"]}})
        elif mtype == "toolresult":
            pending_results.append(text)
        elif mtype == "reasoning":
            continue  # thinking is not sent to the model
        else:
            _flush_tool_group()
            # do not send an empty system message to the LLM (otherwise 422) and never display it
            if role == "system" and not text.strip():
                continue
            # do not send a session system message identical to the settings prompt twice
            # (otherwise the prompt appears twice in the request)
            if role == "system" and prompt and text.strip() == prompt:
                continue
            content: Any = text
            atts = m.get("attachments") or []
            if atts:
                content = [{"type": "text", "text": f"[Datei: {a.get('name', 'datei')}]", "attachment_id": a.get("id")} for a in atts]
                if text:
                    content.append({"type": "text", "text": text})
            wire.append({"role": role, "content": content})
    _flush_tool_group()
    ctx.messages.extend(expand_attachment_parts(wire, attachments_by_id or {}))
    return ctx
