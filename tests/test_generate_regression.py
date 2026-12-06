"""Regression tests for the generation run (MessageService._generate and the
stream block accumulation in app/services/chat.py). They pin the behavior BEFORE the
Lauf weiter refactored is: block completion on type change, ts monotonicity, tool accumulators,
abort/error behavior, persistence batching and the SSE event protocol.

Run against InMemoryUserStore; the LLM stream is mocked. Pro Test genau a
asyncio.run (asyncio.Lock binds to the loop).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.identity import single_user_identity
from app.services.chat import MessageService
from app.services.memory_store import InMemoryUserStore

SECRET = "reg-secret"
EMAIL = "reg@example.com"
BASE = "http://llm.test/v1"


@pytest.fixture()
def user():
    return single_user_identity(SECRET)


@pytest.fixture()
def store():
    return InMemoryUserStore()


@pytest.fixture()
def svc(store):
    return MessageService(store)


def _sse(*deltas) -> str:
    parts = []
    for d in deltas:
        parts.append("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n")
    parts.append("data: [DONE]\n\n")
    return "".join(parts)


def _rows(detail) -> list[tuple[str, str, str, bool]]:
    return [(m.role, m.type, m.text, m.in_context) for m in detail[1]]


def test_reasoning_fallback_key_and_empty_deltas_create_no_blocks(svc, store, user, monkeypatch):
    """delta["reasoning"] (Fallback neben reasoning_content) erzeugt a Reasoning-Block;
    empty/falsy deltas (content "", empty delta) produce no block."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning": "alt-key"}, {"content": ""}, {}, {"content": "Antwort"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        return await store.get_session_detail(user, sid)

    detail = asyncio.run(main())
    assert _rows(detail) == [
        ("assistant", "reasoning", "alt-key", False),
        ("assistant", "message", "Antwort", True),
    ]


def test_toolcalls_without_index_get_sequential_block_ids(svc, store, user, monkeypatch):
    """Fehlt ``index``, it is chosen as the number of previous blocks of that type:
    two toolcalls without index in consecutive chunks land in two blocks."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"tool_calls": [{"function": {"name": "f", "arguments": "{}"}}]})
        yield _sse({"tool_calls": [{"function": {"name": "g", "arguments": "[]"}}]})
        yield _sse({"tool_results": [{"name": "f", "result": "1"}]})
        yield _sse({"tool_results": [{"name": "g", "result": "2"}]})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        return await store.get_session_detail(user, sid)

    detail = asyncio.run(main())
    assert _rows(detail) == [
        ("assistant", "toolcall", "f({})", True),
        ("assistant", "toolcall", "g([])", True),
        ("assistant", "toolresult", "f: 1", True),
        ("assistant", "toolresult", "g: 2", True),
    ]


def test_reused_tool_index_in_later_round_starts_new_block(svc, store, user, monkeypatch):
    """The LLM-Server restarts the tool-call ``index`` at 0 for each assistant round:
    the second round must not accumulate onto the closed block of the first round
    (duplicate name, mushed-together arguments) but lands in its own row."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"tool_calls": [{"index": 0, "function": {"name": "deep_search", "arguments": '{"q":["a"]}'}}]})
        yield _sse({"tool_results": [{"index": 0, "signal": "toolcall_done"}]})
        yield _sse({"tool_results": [{"index": 0, "name": "deep_search", "result": "r1"}]})
        yield _sse({"tool_calls": [{"index": 0, "function": {"name": "deep_search", "arguments": '{"q":["b"]}'}}]})
        yield _sse({"tool_results": [{"index": 0, "signal": "toolcall_done"}]})
        yield _sse({"tool_results": [{"index": 0, "name": "deep_search", "result": "r2"}]})
        yield _sse({"content": "Antwort"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        return await store.get_session_detail(user, sid)

    detail = asyncio.run(main())
    assert _rows(detail) == [
        ("assistant", "toolcall", 'deep_search({"q":["a"]})', True),
        ("assistant", "toolresult", "deep_search: r1", True),
        ("assistant", "toolcall", 'deep_search({"q":["b"]})', True),
        ("assistant", "toolresult", "deep_search: r2", True),
        ("assistant", "message", "Antwort", True),
    ]


def test_toolresult_field_fallbacks(svc, store, user, monkeypatch):
    """Toolresult-Content is read from result OR content/output/text OR function.result/
    function.arguments ; the name from name OR function.name."""

    async def fake_stream(*args, **kwargs):
        yield _sse(
            {
                "tool_results": [
                    {"index": 0, "content": "via-content"},
                    {"index": 1, "output": "via-output"},
                    {"index": 2, "text": "via-text"},
                    {"index": 3, "function": {"name": "fn", "result": "via-fn-result"}},
                    {"index": 4, "function": {"arguments": "via-fn-args"}},
                    {"index": 5, "name": "named", "result": "R"},
                ]
            }
        )

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        return await store.get_session_detail(user, sid)

    detail = asyncio.run(main())
    assert [t for _r, _t, t, _c in _rows(detail)] == [
        "via-content",
        "via-output",
        "via-text",
        "fn: via-fn-result",
        "via-fn-args",
        "named: R",
    ]


def test_block_timestamps_stay_monotonic_with_frozen_clock(svc, store, user, monkeypatch):
    """ts per block = max(now_ms, last+1): even with a stopped clock the
    completion timestamps of the blocks strictly increase."""
    monkeypatch.setattr("app.services.chat.now_ms", lambda: 1000)

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning_content": "r"}, {"content": "m"}, {"tool_calls": [{"index": 0, "function": {"name": "f", "arguments": "{}"}}]})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        detail = await store.get_session_detail(user, sid)
        return [m.ts for m in detail[1] if m.role == "assistant"]

    ts = asyncio.run(main())
    assert len(ts) == 3
    assert all(t >= 1000 for t in ts)
    assert ts == sorted(ts) and len(set(ts)) == len(ts), f"ts strikt steigend: {ts}"


def test_abort_requested_before_generate_discards_everything(svc, store, user, monkeypatch):
    """Abort-Request, the before the Start eintrifft (race after POST /API/chat), is von the
    Generation taken over: nothing is persisted, no error system message."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"content": "x"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        assert svc.request_abort(user, sid) is False  # nothing runs -> Request vorgemerkt
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        detail = await store.get_session_detail(user, sid)
        return sid, detail

    sid, detail = asyncio.run(main())
    assert detail[1] == [], "bei sofortigem Abort landet nichts in der DB"
    assert svc.is_running(user, sid) is False
    assert svc._abort_requested == set(), "Abort-Request wurde konsumiert"


def test_error_event_mid_stream_keeps_closed_blocks_discards_open(svc, store, user, monkeypatch):
    """Error event mid-stream: completed blocks remain persisted, the open
    block is discarded, the error lands as a system message, generating=0."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning_content": "denke"})  # Block 1
        yield _sse({"content": "Teil "})  # closes Block 1, opens Block 2 (message)
        yield 'data: {"error": "kaputt"}\n\n' + "data: [DONE]\n\n"

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})
        detail = await store.get_session_detail(user, sid)
        session = await store.get_session(user, sid)
        return detail, session

    detail, session = asyncio.run(main())
    assert [(t, x) for r, t, x, _c in _rows(detail) if r == "assistant"] == [("reasoning", "denke")]
    system = [m for m in detail[1] if m.role == "system"]
    assert len(system) == 1 and "kaputt" in system[0].text and system[0].in_context is False
    assert session is not None and session.generating is False


def test_generate_passes_stream_contract_through(svc, store, user, monkeypatch):
    """stream_completion bekommt (base_url, api_key, payload) plus settings= and abort=;
    the abort event is exactly the event that request_abort sets (state.generation)."""

    async def main():
        sid = (await store.create_session(user, "S")).id
        seen: dict = {}

        async def fake_stream(base_url, api_key, payload, settings=None, client_factory=None, abort=None, read_timeout_s=None):
            state = svc._sessions[svc._key(user, sid)]
            seen["call"] = (base_url, api_key, payload, settings)
            seen["read_timeout_s"] = read_timeout_s
            seen["abort_is_generation"] = abort is not None and abort is state.generation
            yield _sse({"content": "x"})

        monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)
        await svc.generate(user, sid, BASE, "key-9", {"model": "m1"}, settings={"show_system_prompt": False})
        return seen

    seen = asyncio.run(main())
    assert seen["call"] == (BASE, "key-9", {"model": "m1"}, {"show_system_prompt": False})
    assert seen["read_timeout_s"] is None, "ohne expliziten Timeout wird keiner durchgereicht"
    assert seen["abort_is_generation"] is True


def test_sse_stream_yields_state_snapshot_then_chunk_events_then_done(svc, store, user, monkeypatch):
    """SSE protocol of the service: initial state snapshot, then one chunk event per chunk
    with only the new fragment and increasing seq, at the Ende exactly one done event."""
    release = asyncio.Event()

    async def fake_stream(*args, **kwargs):
        yield _sse({"content": "A"})
        await release.wait()
        yield _sse({"content": "B"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        task = asyncio.create_task(svc.generate(user, sid, BASE, "k", {"messages": []}))
        while not svc.is_running(user, sid):
            await asyncio.sleep(0.01)
        events: list[dict] = []

        async def collect():
            async for ev in svc.stream(user, sid):
                events.append(ev)

        col = asyncio.create_task(collect())
        while not svc._sessions[svc._key(user, sid)].subscribers:
            await asyncio.sleep(0.01)
        release.set()
        await asyncio.wait_for(task, timeout=5)
        await asyncio.wait_for(col, timeout=5)
        return events

    events = asyncio.run(main())
    assert events[-1] == {"type": "done"}
    body = events[:-1]
    assert body[0]["type"] == "state", "erstes Event ist der Voll-Snapshot beim Connect"
    seqs = [e["seq"] for e in body]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), f"seq strikt steigend: {seqs}"
    chunks = [e for e in body if e["type"] == "chunk"]
    assert chunks, "pro Chunk wird ein chunk-Event publiziert"
    frags = [c["text"] for e in chunks for c in e["chunks"]]
    # "A" was fed before the subscribe and is in the initial state snapshot
    assert body[0]["messages"] and body[0]["messages"][-1]["text"] == "A"
    assert frags == ["B"], f"nur die neuen Fragmente werden uebertragen: {frags}"


def test_persist_batches_and_rows_mapping(svc, store, user, monkeypatch):
    """Persistence-Batching: on type change the completed blocks are written in ONE
    add_messages batch (one DB open), the open block only in the final
    flush. Each row is a MessageInput (role/type/text/in_context/created_at=ts)."""
    batches: list[list[dict]] = []
    finals: list[tuple[list[dict], str | None]] = []
    orig_add_messages = store.add_messages
    orig_finalize = store.finalize_generation

    async def spy_add(u, s, messages):
        batches.append([dict(m) for m in messages])
        return await orig_add_messages(u, s, messages)

    async def spy_fin(u, s, messages, error):
        finals.append(([dict(m) for m in messages], error))
        return await orig_finalize(u, s, messages, error)

    monkeypatch.setattr(store, "add_messages", spy_add)
    monkeypatch.setattr(store, "finalize_generation", spy_fin)

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning_content": "r1"}, {"content": "m1"}, {"tool_calls": [{"index": 0, "function": {"name": "f", "arguments": "{}"}}]})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.generate(user, sid, BASE, "k", {"messages": []})

    asyncio.run(main())
    # one batch on type change (reasoning + message closed); the open toolcall block
    # only in the final flush (its add_messages run shows up as the second batch)
    assert [[(m["type"], m["text"]) for m in b] for b in batches] == [
        [("reasoning", "r1"), ("message", "m1")],
        [("toolcall", "f({})")],
    ]
    assert len(finals) == 1 and finals[0][1] is None, "genau ein finaler Flush, ohne Fehler"
    final_rows = finals[0][0]
    assert [(m["type"], m["text"]) for m in final_rows] == [("toolcall", "f({})")]
    all_rows = batches[0] + final_rows
    for m in all_rows:
        assert set(m) == {"role", "type", "text", "in_context", "created_at"}
        assert m["created_at"] > 0
    assert [m["created_at"] for m in all_rows] == sorted(m["created_at"] for m in all_rows)
    by_type = {m["type"]: m for m in all_rows}
    assert by_type["reasoning"]["in_context"] is False
    assert by_type["message"]["in_context"] is True
