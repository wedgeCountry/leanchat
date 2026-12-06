from __future__ import annotations

import asyncio
import json
import time

import httpx

from app.identity import single_user_identity
from app.db import database as dbq
from app.services.chat import MessageService

RealAsyncClient = httpx.AsyncClient

SSE_BODY = (
    b'data: {"choices":[{"delta":{"reasoning_content":"denke"}}]}\n\n'
    b'data: {"choices":[{"delta":{"content":"Hallo"}}]}\n\n'
    b'data: {"choices":[{"delta":{"content":" Welt"}}]}\n\n'
    b'data: {"choices":[{"delta":{"tool_calls":[{"function":{"name":"f","arguments":"{}"}}]}}]}\n\n'
    b"data: [DONE]\n\n"
)

SSE_BODY_TOOLS = (
    b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"f","arguments":"{}"}}]}}]}\n\n'
    b'data: {"choices":[{"delta":{"tool_results":[{"index":0,"name":"f","result":"42 Grad"}]}}]}\n\n'
    b'data: {"choices":[{"delta":{"content":"Antwort"}}]}\n\n'
    b"data: [DONE]\n\n"
)


def _mock_llm(monkeypatch, body: bytes = SSE_BODY):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    return seen


def _new_session(client, auth_headers, name="Test") -> str:
    res = client.post("/api/sessions", json={"name": name}, headers=auth_headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _post_user_message(client, auth_headers, sid: str, text="Hi") -> None:
    res = client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "type": "message", "text": text, "in_context": True},
        headers=auth_headers,
    )
    assert res.status_code == 201, res.text


def _start_chat(client, auth_headers, sid: str, messages=None) -> httpx.Response:
    # model/connection come server-side from the selected llm_models tile
    return client.post(
        "/api/chat",
        json={
            "session_id": sid,
            "messages": messages if messages is not None else [{"role": "user", "content": "Hi"}],
        },
        headers=auth_headers,
    )


def _create_model(client, auth_headers, **fields) -> dict:
    body = {"host": "192.168.1.10", "port": "8000", "model": "gpt-x", **fields}
    res = client.post("/api/settings/models", json=body, headers=auth_headers)
    assert res.status_code == 201, res.text
    return res.json()


def _wait_generation(client, auth_headers, sid: str, timeout: float = 10.0) -> dict:
    """Polls the session until the server-side generation is done."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        res = client.get(f"/api/sessions/{sid}", headers=auth_headers)
        assert res.status_code == 200, res.text
        last = res.json()
        if not last["generating"]:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Generierung wurde nicht fertig ( letzter Stand: {last})")


def test_chat_starts_background_generation_and_persists(client, auth_headers, monkeypatch):
    seen = _mock_llm(monkeypatch)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)

    res = _start_chat(client, auth_headers, sid)
    assert res.status_code == 202
    assert res.json() == {"status": "started"}

    detail = _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://llm.test/v1/chat/completions"
    assert seen["auth"] == "Bearer test-api-key"
    assert seen["body"]["stream"] is True
    assert seen["body"]["messages"] == [{"role": "user", "content": "Hi"}]

    texts = [(m["role"], m["type"], m["text"]) for m in detail["messages"]]
    assert ("user", "message", "Hi") in texts
    assert ("assistant", "reasoning", "denke") in texts
    assert ("assistant", "message", "Hallo Welt") in texts
    assert ("assistant", "toolcall", "f({})") in texts
    # reasoning was persisted before the answer (id order)
    ids = {m["type"]: m["id"] for m in detail["messages"] if m["role"] == "assistant"}
    assert ids["reasoning"] < ids["message"]


def test_chat_marks_session_generating_while_running(client, auth_headers, monkeypatch):
    release = asyncio.Event()

    async def fake_generate(self, user, sid, state, active, *args, **kwargs):
        await self._store.set_generating(user, sid, True)
        try:
            await asyncio.wait_for(release.wait(), timeout=10)
        finally:
            await self._store.set_generating(user, sid, False)

    monkeypatch.setattr(MessageService, "_generate", fake_generate)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)

    res = _start_chat(client, auth_headers, sid)
    assert res.status_code == 202

    deadline = time.time() + 5
    while time.time() < deadline:
        s = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
        if s["generating"]:
            break
        time.sleep(0.05)
    assert s["generating"] is True
    assert client.get("/api/sessions", headers=auth_headers).json()[0]["generating"] is True

    # a second generation for the same session is rejected
    res = _start_chat(client, auth_headers, sid)
    assert res.status_code == 409

    release.set()
    _wait_generation(client, auth_headers, sid)


def test_chat_unknown_session_404(client, auth_headers):
    res = _start_chat(client, auth_headers, "does-not-exist")
    assert res.status_code == 404


def test_chat_abort_endpoint(client, app, auth_headers, monkeypatch):
    observed = {}

    async def fake_generate(self, user, sid, state, abort, *args, **kwargs):
        observed["abort"] = abort
        await asyncio.wait_for(abort.wait(), timeout=10)
        observed["aborted"] = True

    monkeypatch.setattr(MessageService, "_generate", fake_generate)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    deadline = time.time() + 5
    svc = app.state.message_service
    while time.time() < deadline and not any(
        k.endswith(":" + sid) and st.generation is not None for k, st in svc._sessions.items()
    ):
        time.sleep(0.05)
    assert any(k.endswith(":" + sid) and st.generation is not None for k, st in svc._sessions.items())

    res = client.post("/api/chat/abort", json={"session_id": sid}, headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {"status": "aborted"}

    deadline = time.time() + 5
    while time.time() < deadline and not observed:
        time.sleep(0.05)
    assert observed.get("aborted") is True


def test_chat_abort_unknown_session_404(client, auth_headers):
    res = client.post("/api/chat/abort", json={"session_id": "nope"}, headers=auth_headers)
    assert res.status_code == 404


def test_chat_abort_clears_stale_generating_flag(client, app, auth_headers, monkeypatch):
    """Stale generating=1 without a running task (e.g. server restart mid-generation):
    abort resets the flag to 0, otherwise the client polls forever. The discarded abort
    request must not abort a later generation of the same session immediately."""
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    user = single_user_identity("test-secret")
    asyncio.run(app.state.store.set_generating(user, sid, True))
    assert client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"] is True
    assert not any(st.generation for st in app.state.message_service._sessions.values())

    res = client.post("/api/chat/abort", json={"session_id": sid}, headers=auth_headers)
    assert res.status_code == 200
    assert client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"] is False
    assert app.state.message_service._abort_requested == set()

    # new generation of the same session runs normally (no orphaned abort request)
    _mock_llm(monkeypatch)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    assert any(m["text"] == "Hallo Welt" for m in detail["messages"])


def test_chat_heals_stale_generating_flag_instead_of_409(client, app, auth_headers, monkeypatch):
    """Stale generating=1 without a running task (e.g. server restart mid-generation):
    the next POST /api/chat heals the flag in the service (under the session lock) and
    starts normally - instead of returning 409 forever."""
    seen = _mock_llm(monkeypatch)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    user = single_user_identity("test-secret")
    asyncio.run(app.state.store.set_generating(user, sid, True))
    assert client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"] is True
    assert not any(st.generation for st in app.state.message_service._sessions.values())

    res = _start_chat(client, auth_headers, sid)
    assert res.status_code == 202, res.text
    detail = _wait_generation(client, auth_headers, sid)
    assert detail["generating"] is False
    assert seen["body"]["messages"] == [{"role": "user", "content": "Hi"}]
    assert any(m["text"] == "Hallo Welt" for m in detail["messages"])


def test_chat_abort_without_generating_keeps_flag_zero(client, auth_headers):
    sid = _new_session(client, auth_headers)
    res = client.post("/api/chat/abort", json={"session_id": sid}, headers=auth_headers)
    assert res.status_code == 200
    assert client.get(f"/api/sessions/{sid}", headers=auth_headers).json()["generating"] is False


def test_chat_abort_cancels_stalled_upstream_stream(client, app, auth_headers, monkeypatch):
    """Abort must also work when the LLM (still) delivers no chunks: the hung upstream
    read is cancelled. Already completed blocks stay persisted, the open (in-flight)
    block is discarded."""
    pause_s = 30.0

    async def handler(request: httpx.Request) -> httpx.Response:
        async def body():
            yield b'data: {"choices":[{"delta":{"reasoning_content":"denke"}}]}\n\n'
            yield b'data: {"choices":[{"delta":{"content":"Teil A "}}]}\n\n'  # closes the reasoning block
            await asyncio.sleep(pause_s)  # hanging read: message block stays open
            yield b'data: {"choices":[{"delta":{"content":"Teil B"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid, "langsam")
    assert _start_chat(client, auth_headers, sid).status_code == 202

    # wait until the reasoning block is completed and persisted (message block open)
    deadline = time.time() + 5
    while time.time() < deadline:
        detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
        if detail["generating"] and any(m["type"] == "reasoning" for m in detail["messages"]):
            break
        time.sleep(0.05)
    assert detail["generating"] is True
    assert any(m["text"] == "denke" for m in detail["messages"])
    assert not any(m["type"] == "message" and m["role"] == "assistant" for m in detail["messages"])

    t0 = time.time()
    res = client.post("/api/chat/abort", json={"session_id": sid}, headers=auth_headers)
    assert res.status_code == 200
    detail = _wait_generation(client, auth_headers, sid, timeout=5)
    assert time.time() - t0 < pause_s  # abort takes effect immediately, not only after the pause
    texts = [m["text"] for m in detail["messages"]]
    assert "denke" in texts  # completed block is kept
    assert not any("Teil A" in t or "Teil B" in t for t in texts)  # in-flight Block verworfen
    assert not any(m["role"] == "system" for m in detail["messages"]), "Abbruch darf keine Fehlermeldung erzeugen"
    svc = app.state.message_service
    assert not any(st.generation for st in svc._sessions.values())
    assert svc._abort_requested == set()


def test_display_settings_do_not_strip_messages_from_persistence(client, auth_headers, monkeypatch):
    """Display settings (show_reasoning/show_tool_output = off) must not thin out the LLM
    stream server-side: reasoning/toolcall/toolresult are still persisted and afterwards
    present in GET /api/sessions/{id} - otherwise they are missing when re-enabled."""
    _mock_llm(monkeypatch, SSE_BODY_TOOLS)
    client.put(
        "/api/settings",
        json={"show_reasoning": False, "show_tool_output": False},
        headers=auth_headers,
    )
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    types = {(m["role"], m["type"]): m["text"] for m in detail["messages"]}
    assert types[("assistant", "message")] == "Antwort"
    assert types[("assistant", "toolcall")] == "f({})"
    assert types[("assistant", "toolresult")] == "f: 42 Grad"


def test_tool_results_persisted_in_db_even_when_tool_output_hidden(client, app, auth_headers, monkeypatch):
    """Regression: deselecting 'show tool output' -> tool results MUST still land in the
    per-user DB; after re-enabling they reappear (GET /api/sessions/{id} and the next LLM
    request read them from the DB)."""
    seen = _mock_llm(monkeypatch, SSE_BODY_TOOLS)
    client.put("/api/settings", json={"show_tool_output": False}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)

    # public API (source of truth = persisted state): toolcall + toolresult present
    types = {(m["role"], m["type"]): m["text"] for m in detail["messages"]}
    assert types[("assistant", "toolcall")] == "f({})"
    assert types[("assistant", "toolresult")] == "f: 42 Grad"

    # directly in the per-user DB: own toolresult row with the result text
    user = single_user_identity(app.state.config.secret)
    with app.state.db.user_db(user) as con:
        rows = dbq.q_get_messages(con, sid)
    db_types = {(m["role"], m["type"]): m["text"] for m in rows}
    assert db_types[("assistant", "toolcall")] == "f({})"
    assert db_types[("assistant", "toolresult")] == "f: 42 Grad"

    # setting back to 'show' -> the data stays available to the client
    res = client.put("/api/settings", json={"show_tool_output": True}, headers=auth_headers)
    assert res.status_code == 200, res.text
    detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
    assert ("assistant", "toolresult") in [(m["role"], m["type"]) for m in detail["messages"]]

    # next LLM request is built server-side from the DB: paired tool message incl. result
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    tool_msgs = [m for m in seen["body"]["messages"] if m.get("role") == "tool"]
    assert tool_msgs, "Tool-Ergebnis aus der DB fehlt im naechsten LLM-Request"
    assert any("42 Grad" in (m.get("content") or "") for m in tool_msgs)


def test_context_compile_sends_only_selected_messages_even_when_tool_output_hidden(client, auth_headers, monkeypatch):
    """When compiling the LLM context, ONLY the selection (in_context) counts, never the
    display: tool results persisted with show_tool_output=false are sent by default
    (in_context=true); only deselecting via the context checkbox (PATCH in_context=false)
    keeps the tool pair out of the next request, while all other selected messages are
    still included."""
    seen = _mock_llm(monkeypatch, SSE_BODY_TOOLS)
    client.put("/api/settings", json={"show_tool_output": False}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid, "Wetter in Berlin?")
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    by_type = {(m["role"], m["type"]): m for m in detail["messages"]}
    tr_id = by_type[("assistant", "toolresult")]["id"]

    # still selected (default) -> tool pair in the next request despite deselected display
    _post_user_message(client, auth_headers, sid, "Und morgen?")
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    msgs = seen["body"]["messages"]
    assert any(m.get("role") == "tool" and "42 Grad" in (m.get("content") or "") for m in msgs)
    assert any(m.get("tool_calls") for m in msgs)

    # deselect all tool results -> next request contains neither tool message nor
    # tool_calls (an orphan tool would be invalid), but the other selected messages yes
    detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
    tr_ids = [m["id"] for m in detail["messages"] if m["type"] == "toolresult"]
    assert tr_ids and tr_id in tr_ids
    for mid in tr_ids:
        res = client.patch(f"/api/sessions/{sid}/messages/{mid}", json={"in_context": False}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert res.json()["in_context"] is False
    _post_user_message(client, auth_headers, sid, "Noch eine Frage")
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    msgs = seen["body"]["messages"]
    assert not any(m.get("role") == "tool" for m in msgs)
    assert not any(m.get("tool_calls") for m in msgs)
    assert "42 Grad" not in json.dumps(msgs)
    assert {"role": "user", "content": "Wetter in Berlin?"} in msgs
    assert {"role": "user", "content": "Und morgen?"} in msgs
    assert {"role": "user", "content": "Noch eine Frage"} in msgs
    assert any(m.get("role") == "assistant" and m.get("content") == "Antwort" for m in msgs)


def test_chat_filters_system_prompt_from_request_server_side(client, auth_headers, monkeypatch):
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"show_system_prompt": False}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(
        client,
        auth_headers,
        sid,
        messages=[
            {"role": "system", "content": "Du bist ein Assistent."},
            {"role": "user", "content": "Hi"},
        ],
    ).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["body"]["messages"] == [{"role": "user", "content": "Hi"}]


def test_chat_uses_default_model_tile_and_key(client, auth_headers, monkeypatch):
    """Without a session override, the default tile (default_model_id) wins incl. api_key."""
    seen = _mock_llm(monkeypatch)
    # without host/port the stored base of the tile wins
    _create_model(client, auth_headers, host="", port="", base="http://per-user.test/v1", api_key="sk-user", model="tile-model")
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://per-user.test/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-user"
    assert seen["body"]["model"] == "tile-model"


def test_chat_session_model_overrides_default(client, auth_headers, monkeypatch):
    """Session model_id wins over default_model_id (resolve_llm_connection)."""
    seen = _mock_llm(monkeypatch)
    default_tile = _create_model(client, auth_headers, host="default.test", model="default-model")
    session_tile = _create_model(client, auth_headers, host="session.test", model="session-model", api_key="sk-session")
    sid = _new_session(client, auth_headers)
    res = client.put(
        f"/api/sessions/{sid}/settings", json={"model_id": str(session_tile["id"])}, headers=auth_headers
    )
    assert res.status_code == 200, res.text
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://session.test:8000/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-session"
    assert seen["body"]["model"] == "session-model"
    # default_model_id remains untouched
    assert client.get("/api/settings", headers=auth_headers).json()["default_model_id"] == str(default_tile["id"])


def test_chat_dangling_session_model_falls_back_to_default(client, auth_headers, monkeypatch):
    """If session model_id points to a deleted tile in the meantime, default_model_id wins."""
    seen = _mock_llm(monkeypatch)
    default_tile = _create_model(client, auth_headers, host="default.test", model="default-model")
    gone_tile = _create_model(client, auth_headers, host="gone.test", model="gone-model")
    sid = _new_session(client, auth_headers)
    res = client.put(
        f"/api/sessions/{sid}/settings", json={"model_id": str(gone_tile["id"])}, headers=auth_headers
    )
    assert res.status_code == 200, res.text
    assert client.delete(f"/api/settings/models/{gone_tile['id']}", headers=auth_headers).status_code == 204
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://default.test:8000/v1/chat/completions"
    assert seen["body"]["model"] == "default-model"
    assert default_tile["id"] is not None


def test_chat_upstream_error_persisted_as_system_message(client, auth_headers, monkeypatch):
    def handler(request):
        return httpx.Response(500, content=b"boom")

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    errors = [m["text"] for m in detail["messages"] if m["role"] == "system"]
    assert any("HTTP 500" in e for e in errors)
    # the upstream response body must not leak to the client
    assert all("boom" not in e for e in errors)


def test_chat_upstream_422_persisted_with_hint_and_without_body_leak(client, auth_headers, monkeypatch):
    """422 from the LLM (e.g. request body too large): persisted error with a hint about the
    context checkbox; the upstream body must not be passed through."""
    def handler(request):
        return httpx.Response(422, content=b'{"detail":[{"loc":["body","messages"],"msg":"internal-secret-canary"}]}')

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    errors = [m["text"] for m in detail["messages"] if m["role"] == "system"]
    assert any("HTTP 422" in e and "Kontext-Checkbox" in e for e in errors)
    assert all("internal-secret-canary" not in e for e in errors)


def test_context_checkbox_on_toolcall_excludes_tool_pair_from_llm_request(client, auth_headers, monkeypatch):
    """Context checkbox also on tool-call/tool-result bubbles: deselecting the tool call
    omits the pair from the next LLM request (no invalid orphan tool)."""
    seen = _mock_llm(monkeypatch)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid, "Wetter in Berlin?")
    r_tc = client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "assistant", "type": "toolcall", "text": 'get_weather({"city":"Berlin"})', "in_context": True},
        headers=auth_headers,
    )
    r_tr = client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "assistant", "type": "toolresult", "text": "get_weather: 21C", "in_context": True},
        headers=auth_headers,
    )
    assert r_tc.status_code == 201 and r_tr.status_code == 201
    tc_id = r_tc.json()["id"]
    _post_user_message(client, auth_headers, sid, "Und morgen?")

    res = client.patch(f"/api/sessions/{sid}/messages/{tc_id}", json={"in_context": False}, headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["in_context"] is False

    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    msgs = seen["body"]["messages"]
    assert not any(m.get("tool_calls") for m in msgs)
    assert not any(m["role"] == "tool" for m in msgs)
    assert msgs[0] == {"role": "user", "content": "Wetter in Berlin?"}
    assert msgs[-1] == {"role": "user", "content": "Und morgen?"}


def test_chat_rejects_too_many_messages(client, auth_headers):
    sid = _new_session(client, auth_headers)
    res = client.post(
        "/api/chat",
        json={"session_id": sid, "model": "m", "messages": [{"role": "user", "content": "x"}] * 501},
        headers=auth_headers,
    )
    assert res.status_code == 422


def test_chat_server_unreachable_persisted_as_system_message(client, auth_headers, monkeypatch):
    def handler(request):
        raise httpx.ConnectError("Connection refused")

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    detail = _wait_generation(client, auth_headers, sid)
    errors = [m["text"] for m in detail["messages"] if m["role"] == "system"]
    assert any("Fehler" in e and "Connection refused" in e for e in errors)


def test_chat_prepends_system_prompt_from_settings(client, auth_headers, monkeypatch):
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"system_prompt": "Sei freundlich."}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    msgs = seen["body"]["messages"]
    assert msgs[0] == {"role": "system", "content": "Sei freundlich."}
    assert msgs[1] == {"role": "user", "content": "Hi"}


def test_chat_system_prompt_filtered_when_disabled(client, auth_headers, monkeypatch):
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"system_prompt": "Sei freundlich.", "show_system_prompt": False}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["body"]["messages"] == [{"role": "user", "content": "Hi"}]


def test_chat_session_system_prompt_overrides_global(client, auth_headers, monkeypatch):
    """A non-empty session prompt wins over the global settings prompt (resolve_system_prompt)."""
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"system_prompt": "Globaler Prompt."}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    client.put(f"/api/sessions/{sid}/settings", json={"system_prompt": "Session-Prompt."}, headers=auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    msgs = seen["body"]["messages"]
    assert msgs[0] == {"role": "system", "content": "Session-Prompt."}
    assert {"role": "system", "content": "Globaler Prompt."} not in msgs
    assert msgs[1] == {"role": "user", "content": "Hi"}


def test_chat_blank_session_prompt_falls_back_to_global(client, auth_headers, monkeypatch):
    """Empty/whitespace-only session prompt: the global settings prompt is sent."""
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"system_prompt": "Globaler Prompt."}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    client.put(f"/api/sessions/{sid}/settings", json={"system_prompt": "   "}, headers=auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["body"]["messages"][0] == {"role": "system", "content": "Globaler Prompt."}


def test_chat_no_session_prompt_uses_global(client, auth_headers, monkeypatch):
    seen = _mock_llm(monkeypatch)
    client.put("/api/settings", json={"system_prompt": "Globaler Prompt."}, headers=auth_headers)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["body"]["messages"][0] == {"role": "system", "content": "Globaler Prompt."}


def test_chat_uses_host_port_computed_base_url(client, auth_headers, monkeypatch):
    """Regression: host/port of the tile determine the chat URL (single source of truth)."""
    seen = _mock_llm(monkeypatch)
    _create_model(client, auth_headers, host="192.168.1.10", port="8000")
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://192.168.1.10:8000/v1/chat/completions"


def test_chat_uses_env_default_llm_host_port(client, auth_headers, monkeypatch, app):
    """Server-Default host/port (LEANCHAT_LLM_HOST/PORT) drives the chat URL."""
    seen = _mock_llm(monkeypatch)
    app.state.config.default_llm_host = "10.9.8.7"
    app.state.config.default_llm_port = "9999"
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202
    _wait_generation(client, auth_headers, sid)
    assert seen["url"] == "http://10.9.8.7:9999/v1/chat/completions"


def _parse_sse_events(body: str) -> list[dict]:
    return [json.loads(line[len("data: "):]) for line in body.splitlines() if line.startswith("data: ")]


def test_chat_stream_sse_emits_state_events_and_done(client, auth_headers, monkeypatch):
    """GET /api/chat/stream/{sid}: versioned state events from the in-memory state of the
    MessageService (state with seq + messages incl. live messages -> done)."""
    from app.domain import Message

    async def fake_generate(self, user, sid, state, active, *args, **kwargs):
        state.messages.append(Message(id=None, role="assistant", type="message", text="Hallo"))
        state.seq += 1
        self._publish(state)
        await asyncio.sleep(0.05)
        state.messages[-1].text = "Hallo Welt"
        state.seq += 1
        self._publish(state)

    monkeypatch.setattr(MessageService, "_generate", fake_generate)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    with client.stream("GET", f"/api/chat/stream/{sid}", headers=auth_headers) as res:
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        body = res.read().decode("utf-8")

    events = _parse_sse_events(body)
    state_events = [e for e in events if e["type"] == "state"]
    assert events[0]["type"] == "state"
    assert [e["seq"] for e in state_events] == sorted(e["seq"] for e in state_events), "seq muss steigen"
    last = state_events[-1]
    live = [m for m in last["messages"] if m["id"] is None]
    assert live and live[-1]["text"] == "Hallo Welt" and live[-1]["role"] == "assistant"
    assert events[-1]["type"] == "done"


def test_chat_stream_idle_when_nothing_running(client, auth_headers):
    sid = _new_session(client, auth_headers)
    with client.stream("GET", f"/api/chat/stream/{sid}", headers=auth_headers) as res:
        assert res.status_code == 200
        events = _parse_sse_events(res.read().decode("utf-8"))
    assert events == [{"type": "idle"}]


def test_chat_stream_unknown_session_404(client, auth_headers):
    assert client.get("/api/chat/stream/does-not-exist", headers=auth_headers).status_code == 404


def test_chat_stream_publishes_each_chunk_progressively_before_done(client, auth_headers, monkeypatch):
    """Server-side streaming proof: every LLM chunk produces its own state event (growing
    text) — before the final done event arrives."""
    from app.domain import Message

    async def fake_generate(self, user, sid, state, active, *args, **kwargs):
        m = Message(id=None, role="assistant", type="message", text="")
        state.messages.append(m)
        for part in ("Ha", "llo ", "Welt"):
            m.text += part
            state.seq += 1
            self._publish(state)
            await asyncio.sleep(0.02)

    monkeypatch.setattr(MessageService, "_generate", fake_generate)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    with client.stream("GET", f"/api/chat/stream/{sid}", headers=auth_headers) as res:
        assert res.status_code == 200
        body = res.read().decode("utf-8")

    events = _parse_sse_events(body)
    assert events[-1]["type"] == "done", "Stream endet mit done"
    state_events = [e for e in events if e["type"] == "state"]
    # Live message (id=None) grew by exactly one chunk in each event
    live_texts = [
        m["text"] for e in state_events for m in e["messages"] if m["id"] is None and m["role"] == "assistant"
    ]
    assert live_texts == ["Ha", "Hallo ", "Hallo Welt"], f"jeder Chunk einzeln publiziert: {live_texts}"
    seqs = [e["seq"] for e in state_events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "seq steigt pro Event"


def test_chat_stream_sends_heartbeat_ping_while_upstream_stalls(client, app, auth_headers, monkeypatch):
    """Heartbeat end-to-end via the router: if the upstream generation stalls after one
    chunk (no further read), the SSE stream must still send ping events before done -
    otherwise an idle-timeout proxy loses the connection mid-generation."""
    app.state.message_service._sse_heartbeat_s = 0.05

    async def handler(request: httpx.Request) -> httpx.Response:
        async def body():
            yield b'data: {"choices":[{"delta":{"content":"Teil A "}}]}\n\n'
            await asyncio.sleep(0.4)  # haengender Read: keine weiteren Chunks
            yield b'data: {"choices":[{"delta":{"content":"Teil B"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    def factory(**kwargs):
        kwargs.pop("timeout", None)
        return RealAsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("app.services.llm.httpx.AsyncClient", factory)
    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    with client.stream("GET", f"/api/chat/stream/{sid}", headers=auth_headers) as res:
        assert res.status_code == 200
        body = res.read().decode("utf-8")

    events = _parse_sse_events(body)
    pings = [e for e in events if e["type"] == "ping"]
    assert pings, "waehrend des Upstream-Stillstands muessen ping-Events auf dem SSE-Stream erscheinen"
    assert events[-1]["type"] == "done"



def test_chat_stalled_upstream_read_timeout_ends_generation_with_error(client, app, auth_headers, stalled_sse_server):
    """End-to-end: if the LLM upstream stalls mid-stream (no more bytes, but connection
    open), the read timeout must end the generation (error system message persisted,
    generating=0, SSE ends with done) instead of hanging forever - otherwise the bubbles
    stop mid-generation and only abort/refresh helps."""
    app.state.config.default_llm_host = "127.0.0.1"
    app.state.config.default_llm_port = str(stalled_sse_server)
    app.state.config.llm_read_timeout_s = 0.2

    sid = _new_session(client, auth_headers)
    _post_user_message(client, auth_headers, sid)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    with client.stream("GET", f"/api/chat/stream/{sid}", headers=auth_headers) as res:
        assert res.status_code == 200
        body = res.read().decode("utf-8")  # darf nicht ewig haengen

    events = _parse_sse_events(body)
    assert events[-1]["type"] == "done", "SSE-Stream endet mit done statt haengenzubleiben"
    detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
    assert detail["generating"] is False, "generating-Flag wird durch den finalen Flush geheilt"
    assert any(m["role"] == "system" for m in detail["messages"]), "Read-Timeout wird als Fehler-System-Message persistiert"
    texts = [m["text"] for m in detail["messages"]]
    assert not any("Teil A" in t for t in texts), "der offene (nicht abgeschlossene) Block wird bei Fehler verworfen, nie persistiert"
