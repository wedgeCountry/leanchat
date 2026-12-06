"""Invarianten-Tests for the MessageService (app/services/chat.py) — the architektonischen
Regeln as executable Spec:

1. Write funnel: mutations land FIRST in the in-memory state of the service (id=None),
   are Then persisted (write-through: Response erst after erfolgreichem Store-Schreiben)
   and Then as versioniertes SSE-state event publiziert (seq steigt monoton).
2. On persist error, rollback of the memory (never a divergent state).
3. Per-session lock serialisiert konkurrierende Mutationen.
4. Hot state is evicted after TTL and reloaded from the DB (truth at rest) — never
   while a Generation runs.
5. Generation: live messages (id=None) appear in state events, get real ids after
   Persistieren echte ids; at Abort are verworfene Live-Messages from the Memory entfernt.

Laufen against InMemoryUserStore (no SQLite noetig). Pro Test genau a asyncio.run
(asyncio.Lock binds to the loop).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.identity import single_user_identity
from app.models import MessageIn, MessagePatch
from app.services.chat import MessageService
from app.services.memory_store import InMemoryUserStore

SECRET = "svc-secret"
EMAIL = "svc@example.com"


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


def test_write_through_memory_first_then_persist(svc, store, user, monkeypatch):
    """Mutation is already in memory (id=None) while the store write is running; the response
    comes only afterwards and the memory takes over the persisted id."""
    observed = {}
    orig = store.add_message

    async def spy(u, s, msg):
        state = svc._sessions[svc._key(u, s)]
        observed["in_memory_during_persist"] = any(m.id is None and m.text == msg["text"] for m in state.messages)
        out = await orig(u, s, msg)
        observed["persisted_id"] = out.id
        return out

    monkeypatch.setattr(store, "add_message", spy)

    async def main():
        sid = (await store.create_session(user, "S")).id
        res = await svc.add_message(user, sid, MessageIn(role="user", text="Hallo"))
        state = svc._sessions[svc._key(user, sid)]
        detail = await store.get_session_detail(user, sid)
        return sid, res, state, detail

    sid, res, state, detail = asyncio.run(main())
    assert observed["in_memory_during_persist"] is True, "Memory zuerst (id=None waehrend Persist)"
    assert observed["persisted_id"] is not None
    assert res.id == observed["persisted_id"], "Antwort erst nach erfolgreichem Persistieren"
    assert state.messages[-1].id == res.id, "Memory uebernimmt die persistierte id"
    assert detail is not None and detail[1][-1].text == "Hallo", "Store enthaelt die Message ebenfalls"


def test_seq_monotonic_and_state_events_published(svc, store, user):
    async def main():
        sid = (await store.create_session(user, "S")).id
        state = await svc._hot(user, sid)
        q: asyncio.Queue = asyncio.Queue()
        state.subscribers.add(q)
        await svc.add_message(user, sid, MessageIn(role="user", text="eins"))
        await svc.add_message(user, sid, MessageIn(role="user", text="zwei"))
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        return sid, state, events

    sid, state, events = asyncio.run(main())
    assert state.seq == 2, "seq zaehlt jede Mutation"
    assert [e["type"] for e in events] == ["state", "state"]
    seqs = [e["seq"] for e in events]
    assert seqs == [1, 2], f"seq monoton steigend: {seqs}"
    assert events[-1]["messages"][-1]["text"] == "zwei"
    assert all(m["id"] is not None for m in events[-1]["messages"]), "persistierte Messages haben ids"


def test_lock_serializes_concurrent_updates(svc, store, user):
    async def main():
        sid = (await store.create_session(user, "S")).id
        res = await svc.add_message(user, sid, MessageIn(role="user", text="orig"))
        mid = res.id
        await asyncio.gather(
            svc.update_message(user, sid, mid, MessagePatch(text="A")),
            svc.update_message(user, sid, mid, MessagePatch(text="B")),
        )
        return svc._sessions[svc._key(user, sid)]

    state = asyncio.run(main())
    assert state.seq == 3, f"add + 2 updates = seq 3, war {state.seq}"
    assert len(state.messages) == 1, "kein Duplikat durch Race"
    assert state.messages[0].text in ("A", "B"), "letzter Writer gewinnt, deterministisch unter Lock"


def test_rollback_on_persist_failure(svc, store, user, monkeypatch):
    async def boom(u, s, msg):
        raise RuntimeError("DB down")

    monkeypatch.setattr(store, "add_message", boom)

    async def main():
        sid = (await store.create_session(user, "S")).id
        with pytest.raises(RuntimeError):
            await svc.add_message(user, sid, MessageIn(role="user", text="weg damit"))
        return svc._sessions[svc._key(user, sid)]

    state = asyncio.run(main())
    assert state.messages == [], "Memory bleibt bei Persist-Fehler unveraendert (Rollback)"


def test_eviction_reloads_from_store_but_never_during_generation(user, store):
    svc = MessageService(store, hot_ttl_s=0.0)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.add_message(user, sid, MessageIn(role="user", text="persistiert"))
        key = svc._key(user, sid)
        st1 = svc._sessions[key]
        # TTL abgelaufen, no Generation/Subscriber -> evict + reload from the Store
        st2 = await svc._hot(user, sid)
        assert st2 is not st1, "Hot-State wurde evictiert und neu geladen"
        assert [m.text for m in st2.messages] == [m.text for m in st1.messages], "Reload liefert DB-Stand"
        # laufende Generation protects before Eviction
        st2.generation = asyncio.Event()
        st3 = await svc._hot(user, sid)
        assert svc._sessions[key] is st2 and st3 is st2, "keine Eviction waehrend Generierung"

    asyncio.run(main())


def test_generation_live_messages_get_persisted_ids(svc, store, user, monkeypatch):
    async def fake_stream(*args, **kwargs):
        yield _sse({"content": "Teil A "})
        yield _sse({"content": "Teil B"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.add_message(user, sid, MessageIn(role="user", text="Frage"))
        state = svc._sessions[svc._key(user, sid)]
        q: asyncio.Queue = asyncio.Queue()
        state.subscribers.add(q)
        await svc.generate(user, sid, "http://llm.test/v1", "k", {"messages": []})
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        detail = await store.get_session_detail(user, sid)
        return sid, state, events, detail

    sid, state, events, detail = asyncio.run(main())
    frags = [c for e in events if e and e["type"] == "chunk" for c in e["chunks"]]
    assert any(c["kind"] == "message" and c["text"] == "Teil A " and c["append"] for c in frags), (
        "Live-Fragment muss als chunk-Event sichtbar sein, bevor der Block persistiert ist"
    )
    assistant = [m for m in state.messages if m.role == "assistant"]
    assert len(assistant) == 1 and assistant[0].id is not None and assistant[0].text == "Teil A Teil B"
    assert any(m.role == "assistant" and m.text == "Teil A Teil B" for m in detail[1]), "finaler Stand ist persistiert"


def test_abort_discards_live_messages_from_memory(svc, store, user, monkeypatch):
    release = asyncio.Event()

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning_content": "denke "})  # Block 1 (closes  when naechsten Chunk)
        yield _sse({"content": "Teil 1 "})  # opens message-Block
        await release.wait()
        yield _sse({"content": "VERWORFEN"})
        yield "data: [DONE]\n\n"

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        task = asyncio.create_task(svc.generate(user, sid, "http://llm.test/v1", "k", {"messages": []}))
        await asyncio.sleep(0.1)
        assert svc.request_abort(user, sid) is True
        release.set()
        await asyncio.wait_for(task, timeout=5)
        state = svc._sessions[svc._key(user, sid)]
        detail = await store.get_session_detail(user, sid)
        return state, detail

    state, detail = asyncio.run(main())
    assert all(m.id is not None for m in state.messages), "keine Live-Messages (id=None) nach Abort im Memory"
    assert [m.text for m in state.messages if m.role == "assistant"] == ["denke "], "nur abgeschlossener Block bleibt"
    assert [m.text for m in detail[1] if m.role == "assistant"] == ["denke "], "... und in der DB"


def test_subscriber_queue_bounded_drop_oldest_keeps_done_sentinel(svc, store, user):
    """Subscriber queues are begrenzt (maxsize): at Ueberlauf is the aelteste
    state event is discarded (full snapshot, the newest suffices), the None sentinel
    ('done') is never discarded."""

    async def main():
        sid = (await store.create_session(user, "S")).id
        state = await svc._hot(user, sid)
        q: asyncio.Queue = asyncio.Queue(maxsize=3)
        state.subscribers.add(q)
        for _ in range(5):
            state.seq += 1
            svc._publish(state)
        assert q.qsize() == 3, "Queue bleibt begrenzt (Drop-Oldest)"
        svc._put(q, None)  # full queue + sentinel -> oldest state event is discarded
        drained = []
        while not q.empty():
            drained.append(q.get_nowait())
        assert [e["seq"] for e in drained if e is not None] == [4, 5], "die neuesten state-Events bleiben erhalten"
        assert drained[-1] is None, "done-Sentinel ueberlebt die volle Queue"

    asyncio.run(main())


def test_manifest_marks_live_block_as_generating(svc, store, user, monkeypatch):
    """Manifest: persistierte Messages as (id, ts, generating=false), the offene Live-Block
    the laufenden Generation additionally as {id: null, ts: 0, generating: true}."""
    release = asyncio.Event()

    async def fake_stream(*args, **kwargs):
        yield _sse({"content": "A"})
        await release.wait()
        yield _sse({"content": "B"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.add_message(user, sid, MessageIn(role="user", text="Frage"))
        task = asyncio.create_task(svc.generate(user, sid, "http://llm.test/v1", "k", {"messages": []}))
        while not svc.is_running(user, sid):
            await asyncio.sleep(0.01)
        await store.set_generating(user, sid, True)  # direkter generate()-Lauf setzt the DB-Flag not
        while not any(m.id is None for m in svc._sessions[svc._key(user, sid)].messages):
            await asyncio.sleep(0.01)
        man = await svc.manifest(user, sid)
        live = svc.live_message(user, sid)
        live_snapshot = (live[0], live[1].id, live[1].text) if live else None  # before release kopieren (Referenz mutated)
        release.set()
        await asyncio.wait_for(task, timeout=5)
        man_after = await svc.manifest(user, sid)
        return man, live_snapshot, man_after

    man, live_snapshot, man_after = asyncio.run(main())
    assert man["generating"] is True
    assert man["messages"][0]["id"] is not None and man["messages"][0]["generating"] is False
    assert man["messages"][-1] == {"id": None, "ts": 0, "generating": True}
    assert live_snapshot is not None and live_snapshot[1] is None and live_snapshot[2] == "A"
    assert man_after["generating"] is False
    assert man_after["messages"] and all(m["id"] is not None and m["generating"] is False for m in man_after["messages"])


def test_manifest_unknown_session_is_none(svc, user):
    assert asyncio.run(svc.manifest(user, "unbekannt")) is None
    assert svc.live_message(user, "unbekannt") is None


def test_stream_emits_heartbeat_ping_while_generation_stalls(user, store):
    """Heartbeat: keeps the generation silent for longer (e.g. long tool call without
    Chunks), sendet stream() trotzdem regelmaessig ping events - sonst kappt a
    proxy/NAT silently cuts the byte-idle SSE connection after its idle timeout."""
    svc = MessageService(store, sse_heartbeat_s=0.05)

    async def main():
        sid = (await store.create_session(user, "S")).id
        state = await svc._hot(user, sid)
        state.generation = asyncio.Event()  # laufend, aber no Events
        agen = svc.stream(user, sid)
        first = await asyncio.wait_for(agen.__anext__(), timeout=1)
        assert first["type"] == "state"
        pings = 0

        async def collect():
            nonlocal pings
            async for ev in agen:
                if ev["type"] == "ping":
                    pings += 1
                    if pings >= 2:
                        return

        await asyncio.wait_for(collect(), timeout=2)
        await agen.aclose()
        return pings

    assert asyncio.run(main()) >= 2, "mindestens zwei ping-Events waehrend der Stillstandsphase"


def test_finalized_event_published_when_block_closes_mid_stream(svc, store, user, monkeypatch):
    """Per-Bubble-Finalize: closes mid-stream (type change), is
    a finalized event with id/ts the persistierten Blocks publiziert (seq steigt
    monotonically), before the next chunks arrive - the client can thus
    mark the bubble as persisted immediately instead of waiting for the next state snapshot."""

    async def fake_stream(*args, **kwargs):
        yield _sse({"reasoning_content": "denke "})
        yield _sse({"content": "Antwort"})  # closes the reasoning-Block
        yield _sse({"content": " mehr"})

    monkeypatch.setattr("app.services.chat.stream_completion", fake_stream)

    async def main():
        sid = (await store.create_session(user, "S")).id
        await svc.add_message(user, sid, MessageIn(role="user", text="Frage"))
        state = svc._sessions[svc._key(user, sid)]
        q: asyncio.Queue = asyncio.Queue()
        state.subscribers.add(q)
        await svc.generate(user, sid, "http://llm.test/v1", "k", {"messages": []})
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        return events

    events = asyncio.run(main())
    fin = [e for e in events if e and e["type"] == "finalized"]
    assert fin, "kein finalized-Event beim Block-Abschluss publiziert"
    blocks = fin[0]["blocks"]
    assert len(blocks) == 1 and blocks[0]["kind"] == "reasoning"
    assert blocks[0]["id"] is not None and blocks[0]["ts"] > 0, "finalized traegt id+ts des persistierten Blocks"
    seqs = [e["seq"] for e in events if e is not None]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "seq steigt strikt monoton ueber alle Events"
