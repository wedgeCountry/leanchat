"""LLM-Kontext (Chat-History) aus den Session-Nachrichten aufbauen.

Nutzt ``LlmContext`` (vendored Wheel): System-Prompt zuerst,
dann die Nachrichten in Reihenfolge. Toolcalls werden als ``assistant``-Message
mit ``tool_calls`` uebersetzt, Tool-Ergebnisse als gepaarte ``tool``-Message -
damit kann das Modell Tool-Calls von normalem Text unterscheiden.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.models import LlmContext

from ..domain import Attachment
from .files import expand_attachment_parts


def _parse_toolcall(text: str) -> dict[str, str]:
    """Text einer Toolcall-Message -> {"name", "arguments"} (JSON oder ``name(args)``)."""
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
    """Session-Nachrichten (DB-Format) -> LlmContext; ``compile()`` liefert die Wire-Messages."""
    ctx = LlmContext()
    # Whitespace-only-Prompt nicht senden (UI blendet ihn ebenso aus; sonst 422 vom LLM-Server)
    prompt = (system_prompt or "").strip()
    if prompt:
        ctx.add_system_prompt(system_prompt)
    wire: list[dict[str, Any]] = []
    pending_calls: list[dict[str, Any]] = []  # gepufferte tool_calls der aktuellen Tool-Gruppe
    pending_results: list[str] = []  # gepufferte tool_results der aktuellen Tool-Gruppe
    tool_seq = 0

    def _flush_tool_group() -> None:
        # Nur vollstaendige Paare senden: alle tool_calls der Gruppe in EIN assistant-
        # Message (kanonische Form fuer parallele Calls), direkt gefolgt von ihren
        # tool-Messages in derselben Reihenfolge. Ein tool_call ohne tool_result (z. B.
        # Result per Kontext-Checkbox abwaehlt) wuerde das Request ungueltig machen (422).
        # Zwei weitere 422-Fallen strikter Server werden vermieden: reine tool_call-
        # Messages senden "content": "" (leerer String statt null/fehlendem Feld) und
        # die tool_calls werden in eine unmittelbar vorausgehende assistant-Content-
        # Message gemerged statt ein zweites assistant-Message hintereinander zu erzeugen.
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
            continue  # Thinking wird nicht an das Modell gesendet
        else:
            _flush_tool_group()
            # leere System-Nachricht nicht an das LLM senden (sonst 422) und nie anzeigen
            if role == "system" and not text.strip():
                continue
            # System-Message aus der Session, die identisch mit dem Settings-Prompt ist,
            # nicht doppelt senden (sonst steht der Prompt zweimal im Request)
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
