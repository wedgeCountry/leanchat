"""Unit tests for app/services/context.py (LLM history via app.models.LlmContext)."""

from __future__ import annotations

import json
import time

import httpx

from app.services.context import build_llm_context

RealAsyncClient = httpx.AsyncClient


def _db_row(mid, role, mtype, text, in_context=True, attachments=None):
    """Row shape like q_get_messages / GET /api/sessions/{id} (incl. ts, session_id)."""
    return {
        "id": mid,
        "session_id": "s1",
        "role": role,
        "type": mtype,
        "text": text,
        "in_context": in_context,
        "attachments": attachments or [],
        "ts": mid * 1000,
    }


def _msg(mid, role, mtype, text, in_context=True, attachments=None):
    return {"id": mid, "role": role, "type": mtype, "text": text, "in_context": in_context, "attachments": attachments or []}


def test_compile_puts_system_prompt_first_then_messages_in_order():
    ctx = build_llm_context(
        [_msg(1, "user", "message", "Hallo"), _msg(2, "assistant", "message", "Hi!")],
        system_prompt="Sei freundlich.",
    )
    assert ctx.compile() == [
        {"role": "system", "content": "Sei freundlich."},
        {"role": "user", "content": "Hallo"},
        {"role": "assistant", "content": "Hi!"},
    ]


def test_toolcall_becomes_assistant_tool_calls_and_toolresult_pairs_as_tool_message():
    msgs = [
        _msg(1, "user", "message", "Wetter in Berlin?"),
        _msg(2, "assistant", "toolcall", 'get_weather({"city":"Berlin"})'),
        _msg(3, "assistant", "toolresult", 'get_weather: {"temp":"21C"}'),
        _msg(4, "assistant", "message", "Es sind 21C in Berlin."),
    ]
    wire = build_llm_context(msgs).compile()
    assert wire[0] == {"role": "user", "content": "Wetter in Berlin?"}
    assert wire[1]["role"] == "assistant"
    assert wire[1]["tool_calls"] == [
        {"id": "call_2", "type": "function", "function": {"name": "get_weather", "arguments": '{"city":"Berlin"}'}}
    ]
    assert wire[2] == {"role": "tool", "tool_call_id": "call_2", "content": 'get_weather: {"temp":"21C"}'}
    assert wire[3] == {"role": "assistant", "content": "Es sind 21C in Berlin."}


def test_toolcall_json_format_is_parsed():
    import json

    text = json.dumps({"name": "f", "arguments": {"a": 1}})
    wire = build_llm_context([
        _msg(7, "assistant", "toolcall", text),
        _msg(8, "assistant", "toolresult", "f: ok"),
    ]).compile()
    assert wire[0]["tool_calls"][0]["function"] == {"name": "f", "arguments": '{"a": 1}'}
    assert wire[1] == {"role": "tool", "tool_call_id": "call_7", "content": "f: ok"}


def test_reasoning_and_in_context_false_are_excluded():
    msgs = [
        _msg(1, "user", "message", "Hallo"),
        _msg(2, "assistant", "reasoning", "denke...", in_context=False),
        _msg(3, "user", "message", "alt", in_context=False),
    ]
    wire = build_llm_context(msgs).compile()
    assert wire == [{"role": "user", "content": "Hallo"}]


def test_attachments_become_content_parts_and_expand():
    from app.domain import Attachment
    att = Attachment(id=5, name="geheim.txt", mime="text/plain", kind="text", size=3, content="abc")
    msgs = [_msg(1, "user", "message", "lies die Datei", attachments=[{"id": 5, "name": "geheim.txt"}])]
    wire = build_llm_context(msgs, attachments_by_id={5: att}).compile()
    content = wire[0]["content"]
    # purely textual parts are merged into one string (expand_attachment_parts)
    assert isinstance(content, str)
    assert "geheim.txt" in content and "abc" in content and "lies die Datei" in content


# --- DB rows (q_get_messages format) parse safely into the context ---


def test_db_rows_with_toolcall_and_toolresult_compile_to_valid_wire_format():
    rows = [
        _db_row(1, "user", "message", "Wetter in Berlin?"),
        _db_row(2, "assistant", "reasoning", "denke...", in_context=False),
        _db_row(3, "assistant", "message", "Es sind 21C."),
        _db_row(4, "assistant", "toolcall", 'get_weather({"city":"Berlin"})'),
        _db_row(5, "assistant", "toolresult", 'get_weather: {"temp":"21C"}'),
        _db_row(6, "system", "message", "Fehler: HTTP 500", in_context=False),
    ]
    wire = build_llm_context(rows, system_prompt="Du bist nett.").compile()
    assert wire[0] == {"role": "system", "content": "Du bist nett."}
    assert wire[1] == {"role": "user", "content": "Wetter in Berlin?"}
    tool_msgs = [m for m in wire if m.get("tool_calls")]
    assert len(tool_msgs) == 1
    tc = tool_msgs[0]["tool_calls"][0]
    assert tc["id"] == "call_4"
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "get_weather"
    assert json.loads(tc["function"]["arguments"]) == {"city": "Berlin"}
    tool_res = [m for m in wire if m["role"] == "tool"]
    assert len(tool_res) == 1
    assert tool_res[0]["tool_call_id"] == "call_4"  # paired with the toolcall
    assert "21C" in tool_res[0]["content"]
    # reasoning and system errors (in_context=False) are missing
    assert not any(m["role"] == "system" and m.get("content") == "Fehler: HTTP 500" for m in wire)
    assert not any(m.get("content") == "denke..." for m in wire)


def test_db_rows_malformed_tool_text_do_not_crash():
    rows = [
        _db_row(1, "assistant", "toolcall", ""),
        _db_row(2, "assistant", "toolcall", "name("),
        _db_row(3, "assistant", "toolcall", "weird"),
        _db_row(4, "assistant", "toolresult", ""),
        _db_row(5, "assistant", "toolresult", "only result"),
        _db_row(6, "user", "message", None),
    ]
    wire = build_llm_context(rows).compile()
    tool_calls = [m for m in wire if m.get("tool_calls")]
    # all paired calls land in ONE assistant message; the third call has no result and
    # is discarded (no invalid dangling tool_calls in the request)
    assert len(tool_calls) == 1
    assert len(tool_calls[0]["tool_calls"]) == 2
    assert tool_calls[0]["tool_calls"][0]["function"]["arguments"] == "{}"
    tool_res = [m for m in wire if m["role"] == "tool"]
    assert len(tool_res) == 2  # both results paired (FIFO)
    assert {r["tool_call_id"] for r in tool_res} == {c["id"] for c in tool_calls[0]["tool_calls"]}
    assert wire[-1] == {"role": "user", "content": ""}


def test_parallel_toolcalls_group_into_one_assistant_message_before_their_tool_results():
    """Deep-research stream with parallel tool calls: tool_calls [0,1] in one delta, then
    tool_results [0,1] -> DB order toolcall, toolcall, toolresult, toolresult. This must
    become ONE assistant message with both tool_calls directly followed by both tool
    messages - a tool result before the assistant message (or before its tool_call)
    would be invalid (422) or the model never sees the results."""
    rows = [
        _db_row(1, "user", "message", "Recherchiere X"),
        _db_row(2, "assistant", "toolcall", 'search({"q":"a"})'),
        _db_row(3, "assistant", "toolcall", 'search({"q":"b"})'),
        _db_row(4, "assistant", "toolresult", "search: ERGEBNIS A"),
        _db_row(5, "assistant", "toolresult", "search: ERGEBNIS B"),
        _db_row(6, "assistant", "message", "Zusammenfassung"),
        _db_row(7, "user", "message", "Was kam bei A raus?"),
    ]
    wire = build_llm_context(rows).compile()
    tool_call_msgs = [m for m in wire if m.get("tool_calls")]
    assert len(tool_call_msgs) == 1
    assert [c["id"] for c in tool_call_msgs[0]["tool_calls"]] == ["call_2", "call_3"]
    tool_res = [m for m in wire if m["role"] == "tool"]
    assert [r["tool_call_id"] for r in tool_res] == ["call_2", "call_3"]
    assert [r["content"] for r in tool_res] == ["search: ERGEBNIS A", "search: ERGEBNIS B"]
    # the assistant message with tool_calls comes directly before ALL tool messages
    idx = wire.index(tool_call_msgs[0])
    assert wire[idx + 1]["role"] == "tool" and wire[idx + 2]["role"] == "tool"
    assert wire[0] == {"role": "user", "content": "Recherchiere X"}
    assert wire[-1] == {"role": "user", "content": "Was kam bei A raus?"}


def test_deselected_toolresult_drops_whole_tool_group_instead_of_dangling_tool_calls():
    """Deselect only the toolresult bubbles: the associated tool call must not end up in
    the request as an assistant message with unanswered tool_calls (422)."""
    rows = [
        _db_row(1, "user", "message", "Recherchiere X"),
        _db_row(2, "assistant", "toolcall", 'search({"q":"a"})'),
        _db_row(3, "assistant", "toolcall", 'search({"q":"b"})'),
        _db_row(4, "assistant", "toolresult", "search: ERGEBNIS A", in_context=False),
        _db_row(5, "assistant", "toolresult", "search: ERGEBNIS B", in_context=False),
        _db_row(6, "user", "message", "Was kam bei A raus?"),
    ]
    wire = build_llm_context(rows).compile()
    assert not any(m.get("tool_calls") for m in wire)
    assert not any(m["role"] == "tool" for m in wire)
    assert [m["role"] for m in wire] == ["user", "user"]


def test_partially_deselected_results_keep_only_complete_pairs():
    """Of two parallel tool calls only one result in the context: only the complete pair
    (first call + first result) is sent, the request stays valid."""
    rows = [
        _db_row(1, "user", "message", "Recherchiere X"),
        _db_row(2, "assistant", "toolcall", 'search({"q":"a"})'),
        _db_row(3, "assistant", "toolcall", 'search({"q":"b"})'),
        _db_row(4, "assistant", "toolresult", "search: ERGEBNIS A"),
        _db_row(5, "assistant", "toolresult", "search: ERGEBNIS B", in_context=False),
    ]
    wire = build_llm_context(rows).compile()
    tool_call_msgs = [m for m in wire if m.get("tool_calls")]
    assert len(tool_call_msgs) == 1
    assert [c["id"] for c in tool_call_msgs[0]["tool_calls"]] == ["call_2"]
    tool_res = [m for m in wire if m["role"] == "tool"]
    assert len(tool_res) == 1 and tool_res[0]["tool_call_id"] == "call_2"
    assert tool_res[0]["content"] == "search: ERGEBNIS A"


def test_tool_call_assistant_message_sends_empty_string_content():
    """Pure tool_call assistant messages send "content": "" - neither null nor a missing
    content field passes every Pydantic model (str like Optional[str]); both otherwise
    yield 422 before the request reaches the completion endpoint."""
    rows = [
        _db_row(1, "user", "message", "Wetter?"),
        _db_row(2, "assistant", "toolcall", 'get_weather({"city":"Berlin"})'),
        _db_row(3, "assistant", "toolresult", "get_weather: 21C"),
    ]
    wire = build_llm_context(rows).compile()
    tc_msg = next(m for m in wire if m.get("tool_calls"))
    assert tc_msg["content"] == ""
    assert tc_msg["tool_calls"][0]["id"] == "call_2"
    assert wire[wire.index(tc_msg) + 1] == {"role": "tool", "tool_call_id": "call_2", "content": "get_weather: 21C"}


def test_tool_calls_merge_into_preceding_assistant_content_message():
    """assistant content directly before tool calls is merged with the tool_calls into ONE
    assistant message - two assistant messages in a row yield 422 on strict LLM servers."""
    rows = [
        _db_row(1, "user", "message", "Recherchiere X"),
        _db_row(2, "assistant", "message", "Ich recherchiere das fuer dich ..."),
        _db_row(3, "assistant", "toolcall", 'search({"q":"a"})'),
        _db_row(4, "assistant", "toolcall", 'search({"q":"b"})'),
        _db_row(5, "assistant", "toolresult", "search: ERG A"),
        _db_row(6, "assistant", "toolresult", "search: ERG B"),
        _db_row(7, "user", "message", "Danke"),
    ]
    wire = build_llm_context(rows).compile()
    # keine zwei assistant-Messages hintereinander
    for i in range(1, len(wire)):
        assert not (wire[i]["role"] == "assistant" and wire[i - 1]["role"] == "assistant"), f"consecutive assistant at {i}"
    assistant_msgs = [m for m in wire if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    # both tool_calls are merged into the preceding assistant content message
    assert assistant_msgs[0]["content"] == "Ich recherchiere das fuer dich ..."
    assert [c["id"] for c in assistant_msgs[0]["tool_calls"]] == ["call_3", "call_4"]
    # the tool messages follow this one assistant message directly (not in between)
    idx = wire.index(assistant_msgs[0])
    tool_res = [m for m in wire if m["role"] == "tool"]
    assert [wire[idx + 1], wire[idx + 2]] == tool_res
    assert [r["tool_call_id"] for r in tool_res] == ["call_3", "call_4"]
    assert wire[-1] == {"role": "user", "content": "Danke"}


def test_toolresult_without_preceding_toolcall_is_skipped():
    """A tool message without a matching tool_call is invalid (422 on strict servers)."""
    rows = [
        _db_row(1, "assistant", "toolresult", "f: ok"),
        _db_row(2, "user", "message", "Hallo"),
    ]
    wire = build_llm_context(rows).compile()
    assert [m["role"] for m in wire] == ["user"]


def test_excluded_toolcall_drops_its_toolresult_from_wire():
    """Deselect the context checkbox on the tool call -> the tool result does not end up as an orphan in the request."""
    rows = [
        _db_row(1, "user", "message", "Wetter in Berlin?"),
        _db_row(2, "assistant", "toolcall", 'get_weather({"city":"Berlin"})', in_context=False),
        _db_row(3, "assistant", "toolresult", "get_weather: 21C", in_context=True),
        _db_row(4, "assistant", "message", "Es sind 21C."),
    ]
    wire = build_llm_context(rows).compile()
    assert not any(m.get("tool_calls") for m in wire)
    assert not any(m["role"] == "tool" for m in wire)
    assert [m["role"] for m in wire] == ["user", "assistant"]


def test_empty_system_message_is_never_sent_to_llm():
    rows = [
        _db_row(1, "system", "message", ""),
        _db_row(2, "system", "message", "   "),
        _db_row(3, "user", "message", "Hallo"),
    ]
    wire = build_llm_context(rows).compile()
    assert wire == [{"role": "user", "content": "Hallo"}]


def test_whitespace_only_system_prompt_setting_is_not_sent():
    """A whitespace-only prompt from the settings must not go out as an empty system message
    (the UI hides the bubble; strict LLM servers would otherwise return 422)."""
    wire = build_llm_context([_msg(1, "user", "message", "Hallo")], system_prompt="   ").compile()
    assert wire == [{"role": "user", "content": "Hallo"}]


def test_session_system_message_identical_to_settings_prompt_is_not_duplicated():
    """Settings prompt + identical system message in the session -> prompt only once in the
    request (otherwise it appears twice on the wire and the bubble twice in the UI)."""
    rows = [
        _db_row(1, "system", "message", "Du bist nett."),
        _db_row(2, "user", "message", "Hallo"),
    ]
    wire = build_llm_context(rows, system_prompt="Du bist nett.").compile()
    assert [m for m in wire if m["role"] == "system"] == [{"role": "system", "content": "Du bist nett."}]
    assert wire[-1] == {"role": "user", "content": "Hallo"}


def test_session_system_message_different_from_settings_prompt_is_kept():
    rows = [
        _db_row(1, "system", "message", "Sei kurz."),
        _db_row(2, "user", "message", "Hallo"),
    ]
    wire = build_llm_context(rows, system_prompt="Du bist nett.").compile()
    assert [m["content"] for m in wire if m["role"] == "system"] == ["Du bist nett.", "Sei kurz."]


def test_db_session_messages_roundtrip_through_api(client, auth_headers, monkeypatch):
    """End-to-end: toolcall/toolresult land in the DB and are sent to the LLM as valid
    tool_calls/tool messages on the next request."""
    sse = (
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"get_weather","arguments":"{\\"city\\":\\"Berlin\\"}"}}]}}]}\n\n'
        b'data: {"choices":[{"delta":{"tool_results":[{"index":0,"name":"get_weather","result":"{\\"temp\\":\\"21C\\"}"}]}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"Es sind 21C in Berlin."}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)

    sid = client.post("/api/sessions", json={"name": "ctx"}, headers=auth_headers).json()["id"]
    client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "type": "message", "text": "Wetter in Berlin?", "in_context": True},
        headers=auth_headers,
    )
    res = client.post("/api/chat", json={"session_id": sid, "model": "m"}, headers=auth_headers)
    assert res.status_code == 202

    deadline = time.time() + 10
    while time.time() < deadline:
        detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
        if not detail["generating"]:
            break
        time.sleep(0.05)

    # the next request builds the context from the DB messages
    seen.clear()
    client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "type": "message", "text": "Und morgen?", "in_context": True},
        headers=auth_headers,
    )
    res = client.post("/api/chat", json={"session_id": sid, "model": "m"}, headers=auth_headers)
    assert res.status_code == 202
    deadline = time.time() + 10
    while time.time() < deadline:
        if not client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"]:
            break
        time.sleep(0.05)

    msgs = seen["body"]["messages"]
    assert msgs[0] == {"role": "user", "content": "Wetter in Berlin?"}
    tc_msgs = [m for m in msgs if m.get("tool_calls")]
    assert len(tc_msgs) == 1 and tc_msgs[0]["role"] == "assistant"
    assert tc_msgs[0]["tool_calls"][0]["function"]["name"] == "get_weather"
    assert json.loads(tc_msgs[0]["tool_calls"][0]["function"]["arguments"]) == {"city": "Berlin"}
    tool_res = [m for m in msgs if m["role"] == "tool"]
    assert len(tool_res) == 1
    assert tool_res[0]["tool_call_id"] == tc_msgs[0]["tool_calls"][0]["id"]
    assert "21C" in tool_res[0]["content"]
    assert {"role": "assistant", "content": "Es sind 21C in Berlin."} in msgs
    assert msgs[-1] == {"role": "user", "content": "Und morgen?"}


def _run_generation(client, auth_headers, sid):
    res = client.post("/api/chat", json={"session_id": sid, "model": "m"}, headers=auth_headers)
    assert res.status_code == 202
    deadline = time.time() + 10
    while time.time() < deadline:
        if not client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"]:
            return
        time.sleep(0.05)
    raise AssertionError("Generierung wurde nicht fertig")


def test_parallel_toolcalls_roundtrip_through_api_stay_valid_for_next_request(client, auth_headers, monkeypatch):
    """Deep-research stream with parallel tool calls (tool_calls [0,1] in one delta, then
    tool_results [0,1]): on the next request both tool_calls must go to the LLM in ONE
    assistant message directly followed by both tool messages - otherwise a strict server
    rejects the request (422) or the model never sees the long tool results
    ('not enough context')."""
    sse = (
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"search","arguments":"{\\"q\\":\\"a\\"}"}},{"index":1,"function":{"name":"search","arguments":"{\\"q\\":\\"b\\"}"}}]}}]}\n\n'
        b'data: {"choices":[{"delta":{"tool_results":[{"index":0,"name":"search","result":"ERGEBNIS A"},{"index":1,"name":"search","result":"ERGEBNIS B"}]}}]}\n\n'
        b'data: {"choices":[{"delta":{"content":"Zusammenfassung."}}]}\n\n'
        b"data: [DONE]\n\n"
    )
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)

    sid = client.post("/api/sessions", json={"name": "ctx-parallel"}, headers=auth_headers).json()["id"]
    client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "type": "message", "text": "Recherchiere X", "in_context": True},
        headers=auth_headers,
    )
    _run_generation(client, auth_headers, sid)

    # the next request builds the context from the DB messages (order:
    # toolcall, toolcall, toolresult, toolresult)
    seen.clear()
    client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "type": "message", "text": "Was kam bei A raus?", "in_context": True},
        headers=auth_headers,
    )
    _run_generation(client, auth_headers, sid)

    msgs = seen["body"]["messages"]
    tc_msgs = [m for m in msgs if m.get("tool_calls")]
    assert len(tc_msgs) == 1 and tc_msgs[0]["role"] == "assistant"
    assert [c["id"] for c in tc_msgs[0]["tool_calls"]] == ["call_2", "call_3"]
    assert [c["function"]["name"] for c in tc_msgs[0]["tool_calls"]] == ["search", "search"]
    tool_res = [m for m in msgs if m["role"] == "tool"]
    assert len(tool_res) == 2
    assert [r["tool_call_id"] for r in tool_res] == ["call_2", "call_3"]
    assert [r["content"] for r in tool_res] == ["search: ERGEBNIS A", "search: ERGEBNIS B"]
    # ONE assistant message with both tool_calls, directly followed by both tool messages
    idx = msgs.index(tc_msgs[0])
    assert msgs[idx + 1]["role"] == "tool" and msgs[idx + 2]["role"] == "tool"
    assert msgs[0] == {"role": "user", "content": "Recherchiere X"}
    assert msgs[-1] == {"role": "user", "content": "Was kam bei A raus?"}
