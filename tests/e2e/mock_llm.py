"""Minimal mock of an OpenAI-compatible endpoint for the GUI tests.

Start: ``uvicorn mock_llm:app --port <port>`` (from this directory).
Answers ``POST /v1/chat/completions`` with an SSE stream. Default response
(in agent-typical order): reasoning_content, tool_call, tool_result, content.
Trigger in the text of the last user message: "doppelzyklus" (two full
reasoning/toolcall/toolresult/message cycles in one stream), "langsam" (abort test),
"lang" (long answer), "oneline" (one long line), "vielechunks" (long answer in
several chunks with pause - expand mode chosen during the stream must survive after stream end
), "denkslow" (reasoning in several chunks with pause - live streaming of the
thinking bubble), file content -> file answer.

The mock also records every request body: ``GET /received`` returns the list of all
recorded ``POST /chat/completions`` bodies (JSON), ``POST /received/clear`` clears them -
for e2e assertions on the context sent to the LLM.
"""

from __future__ import annotations

import asyncio
import json

# Recorded request bodies (only /chat/completions), see GET /received
_received: list[dict] = []


async def _json_response(send, payload: bytes, status: int = 200) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": payload, "more_body": False})


async def app(scope, receive, send):
    if scope["type"] != "http":
        return

    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break

    if scope["method"] == "GET" and scope["path"] == "/received":
        await _json_response(send, json.dumps(_received).encode())
        return
    if scope["method"] == "POST" and scope["path"] == "/received/clear":
        _received.clear()
        await _json_response(send, b'{"ok":true}')
        return

    if scope["path"].endswith("/chat/completions"):
        try:
            req = json.loads(body)
        except Exception:
            req = {}
        _received.append(req)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream"),
                    (b"cache-control", b"no-cache"),
                ],
            }
        )
        last = req.get("messages", [])[-1] if req.get("messages") else {}
        content = last.get("content", "")
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content)
        file_read = "Krokodil-Ledertasche" in str(content)
        lorem_read = "Lorem ipsum dolor sit amet" in str(content)
        if file_read:
            # The file attachment of the last message was sent along as text:
            # the LLM "reads" it and answers with the secret word.
            chunks = [
                {"choices": [{"delta": {"content": "Die Datei enthält das geheime Wort: Krokodil-Ledertasche"}}]},
            ]
        elif lorem_read:
            chunks = [
                {"choices": [{"delta": {"content": "Die Datei enthält Lorem ipsum (20 Zeilen)."}}]},
            ]
        elif "denkslow" in str(content):
            # Reasoning in several chunks with pause, then a short answer: to test
            # that the reasoning bubble appears live (during the stream) and grows
            chunks = [
                {"choices": [{"delta": {"reasoning_content": "Denke Teil 1... "}}]},
                {"choices": [{"delta": {"reasoning_content": "Denke Teil 2... "}}]},
                {"choices": [{"delta": {"reasoning_content": "Denke Teil 3... "}}]},
                {"choices": [{"delta": {"content": "Fertig"}}]},
            ]
        elif "vielechunks" in str(content):
            # Long answer in several chunks with pause: to test that an expand mode
            # chosen during the stream survives the refresh after stream end
            chunks = [
                {"choices": [{"delta": {"content": "\n".join(f"Zeile {i}" for i in range(1, 6))}}]},
                {"choices": [{"delta": {"content": "\n" + "\n".join(f"Zeile {i}" for i in range(6, 11))}}]},
                {"choices": [{"delta": {"content": "\n" + "\n".join(f"Zeile {i}" for i in range(11, 16))}}]},
            ]
        elif "chunky" in str(content):
            # Several content chunks with pause in between: to test that the client
            # the Stream stufenweise (bit by bit) sieht
            chunks = [
                {"choices": [{"delta": {"content": "Alpha "}}]},
                {"choices": [{"delta": {"content": "Beta "}}]},
                {"choices": [{"delta": {"content": "Gamma "}}]},
                {"choices": [{"delta": {"content": "Delta"}}]},
            ]
        elif "langsam" in str(content):
            # Slow stream with pause: to test abort (partial output is kept)
            chunks = [
                {"choices": [{"delta": {"content": "Teil A "}}]},
                {"choices": [{"delta": {"content": "Teil B"}}]},
            ]
        elif "lang" in str(content):
            # Long multi-line answer: to test the bubble clamp cycle
            chunks = [
                {"choices": [{"delta": {"content": "\n".join(f"Zeile {i}" for i in range(1, 16))}}]},
            ]
        elif "oneline" in str(content):
            # A single very long line: collapsed may show only one GUI line
            chunks = [
                {"choices": [{"delta": {"content": "Lorem ipsum dolor sit amet " * 40}}]},
            ]
        elif "doppelzyklus" in str(content):
            # Two full cycles in a stream: reasoning, toolcall, toolresult, message,
            # then again reasoning, toolcall, toolresult, message
            chunks = [
                {"choices": [{"delta": {"reasoning_content": "Denken eins... "}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "get_weather", "arguments": '{"city":"Berlin"}'}}]}}]},
                {"choices": [{"delta": {"tool_results": [{"index": 0, "name": "get_weather", "result": "21 Grad, sonnig"}]}}]},
                {"choices": [{"delta": {"content": "Antwort eins"}}]},
                {"choices": [{"delta": {"reasoning_content": "Denken zwei... "}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 1, "function": {"name": "get_time", "arguments": '{"tz":"Europe/Berlin"}'}}]}}]},
                {"choices": [{"delta": {"tool_results": [{"index": 1, "name": "get_time", "result": "12:00 Uhr"}]}}]},
                {"choices": [{"delta": {"content": "Antwort zwei"}}]},
            ]
        else:
            chunks = [
                {"choices": [{"delta": {"reasoning_content": "Ich denke nach... "}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "get_weather", "arguments": '{"city":"Berlin"}'}}]}}]},
                {"choices": [{"delta": {"tool_results": [{"index": 0, "name": "get_weather", "result": "Z1\\nZ2\\nZ3"}]}}]},
                {"choices": [{"delta": {"content": "Hallo"}}]},
                {"choices": [{"delta": {"content": " Welt"}}]},
            ]
        text = str(content)
        slow = "langsam" in text
        chunky = "chunky" in text or "vielechunks" in text
        denkslow = "denkslow" in text
        delay = 10.0 if slow else (0.8 if denkslow else (0.4 if chunky else 0.02))
        for chunk in chunks:
            await send(
                {
                    "type": "http.response.body",
                    "body": ("data: " + json.dumps(chunk) + "\n\n").encode(),
                    "more_body": True,
                }
            )
            await asyncio.sleep(delay)
        await send({"type": "http.response.body", "body": b"data: [DONE]\n\n", "more_body": False})
    else:
        await send(
            {
                "type": "http.response.start",
                "status": 404,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"error":"not found"}', "more_body": False})
