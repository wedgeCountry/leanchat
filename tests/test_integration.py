"""Integration tests across multiple endpoints (TestClient + real app).

- Concurrent generations of two sessions must not affect each other
  (per-session generating flag / abort key).
- Settings and sessions must survive an app restart (new app instance on
  the same data directory).
- Abort via the API keeps the streamed partial output (end-to-end).
"""

from __future__ import annotations

import asyncio
import time

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.chat import MessageService


def _new_session(client, headers, name="Int") -> str:
    res = client.post("/api/sessions", json={"name": name}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _start_chat(client, headers, sid: str):
    return client.post(
        "/api/chat",
        json={"session_id": sid, "model": "m", "messages": [{"role": "user", "content": "Hi"}]},
        headers=headers,
    )


def _wait_generating(client, headers, sid: str, timeout: float = 5.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = client.get(f"/api/sessions/{sid}", headers=headers).json()
        if not last["generating"]:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Generierung wurde nicht fertig: {last}")


def test_concurrent_generations_of_two_sessions_are_independent(client, auth_headers, monkeypatch):
    """Regression: generating flag and abort key are scoped per session."""
    gates = {}

    async def fake_generate(self, user, sid, state, active, *args, **kwargs):
        gate = asyncio.Event()
        gates[sid] = gate
        await self._store.set_generating(user, sid, True)
        try:
            await asyncio.wait_for(gate.wait(), timeout=10)
        finally:
            await self._store.set_generating(user, sid, False)

    monkeypatch.setattr(MessageService, "_generate", fake_generate)

    sid_a = _new_session(client, auth_headers, "A")
    sid_b = _new_session(client, auth_headers, "B")

    assert _start_chat(client, auth_headers, sid_a).status_code == 202
    # second session may start immediately despite the first generation still running (no global 409)
    assert _start_chat(client, auth_headers, sid_b).status_code == 202

    # Both sessions are marked "generating" independently
    deadline = time.time() + 5
    while time.time() < deadline:
        gen_a = client.get(f"/api/sessions/{sid_a}", headers=auth_headers).json()["generating"]
        gen_b = client.get(f"/api/sessions/{sid_b}", headers=auth_headers).json()["generating"]
        if gen_a and gen_b:
            break
        time.sleep(0.05)
    assert gen_a and gen_b

    for gate in gates.values():
        gate.set()
    assert _wait_generating(client, auth_headers, sid_a)["generating"] is False
    assert _wait_generating(client, auth_headers, sid_b)["generating"] is False


def test_settings_and_sessions_survive_app_restart(config):
    """New app instance on the same data directory sees old data."""
    app1 = create_app(config=config)
    client1 = TestClient(app1)
    res = client1.post(
        "/api/settings/models",
        json={"host": "10.0.0.9", "port": "1234", "model": "gpt-restart"},
    )
    assert res.status_code == 201, res.text
    mid = res.json()["id"]
    res = client1.put(
        "/api/settings",
        json={"theme": "dark", "default_model_id": str(mid), "system_prompt": "Bleib dran."},
    )
    assert res.status_code == 200, res.text
    sid = _new_session(client1, {}, "Restart-Session")
    res = client1.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "user", "text": "Hallo Restart"},
    )
    assert res.status_code == 201, res.text

    # "Neustart": frische App-Instanz, gleiches Datenverzeichnis
    app2 = create_app(config=config)
    client2 = TestClient(app2)

    settings = client2.get("/api/settings").json()
    assert settings["theme"] == "dark"
    assert settings["default_model_id"] == str(mid)
    assert settings["system_prompt"] == "Bleib dran."
    models = client2.get("/api/settings/models").json()
    assert [m["model"] for m in models] == ["gpt-restart"]
    assert models[0]["host"] == "10.0.0.9"

    sessions = client2.get("/api/sessions").json()
    assert [s["id"] for s in sessions] == [sid]
    detail = client2.get(f"/api/sessions/{sid}").json()
    assert [m["text"] for m in detail["messages"]] == ["Hallo Restart"]


def test_abort_via_api_discards_inflight_block_end_to_end(client, app, auth_headers, monkeypatch):
    """End-to-end: POST /API/chat/abort mid-stream - the completed block remains
    persisted, the open (in-flight) block is discarded (not in the session)."""

    async def fake_stream(*args, **kwargs):
        yield 'data: {"choices":[{"delta":{"reasoning_content":"denke"}}]}\n\n'
        yield 'data: {"choices":[{"delta":{"content":"Teil "}}]}\n\n'  # closes reasoning-Block
        for _ in range(500):
            if any(st.generation is not None and st.generation.is_set() for st in app.state.message_service._sessions.values()):
                break
            await asyncio.sleep(0.01)
        yield 'data: {"choices":[{"delta":{"content":"VERWORFEN"}}]}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    sid = _new_session(client, auth_headers)
    assert _start_chat(client, auth_headers, sid).status_code == 202

    deadline = time.time() + 5
    while time.time() < deadline:
        detail = client.get(f"/api/sessions/{sid}", headers=auth_headers).json()
        if detail["generating"] and any(m["type"] == "reasoning" for m in detail["messages"]):
            break
        time.sleep(0.05)
    assert any(m["text"] == "denke" for m in detail["messages"])

    res = client.post("/api/chat/abort", json={"session_id": sid}, headers=auth_headers)
    assert res.status_code == 200

    detail = _wait_generating(client, auth_headers, sid)
    texts = [m["text"] for m in detail["messages"] if m["role"] == "assistant"]
    assert texts == ["denke"]  # only the completed block; "Part "/"DISCARDED" discarded
    assert not any(m["role"] == "system" for m in detail["messages"])
