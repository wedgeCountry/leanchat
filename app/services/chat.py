"""Service layer for message content: the only source from which the frontend gets its
chunks and messages, and the only write funnel (single write funnel).

``MessageService`` holds the full in-memory state per "hot" session
(``_SessionState``: message list + seq + lock + SSE subscribers + running generation).
Rule: every mutation is first applied to the in-memory messages (under the per-session
lock), then persisted via ``UserStoreProtocol`` (write-through: the HTTP response comes
only after a successful persist) and then published as a versioned SSE event (``state``
with seq). Conversely, the database "at rest" is the source of truth: on first touch
the state is loaded from the store (``_hot``), after the TTL without activity it is
evicted.

The frontend streams live data via SSE (``GET /api/chat/stream/{sid}``, events ``state``
on connect/on mutations, ``chunk`` with only the new fragments during generation, then
``done``/``idle``); the poll uses the lightweight manifest
(``GET /api/sessions/{sid}/manifest`` + ``GET /api/sessions/{sid}/messages/{mid}`` on
divergent ts) and remains the source of truth for the persisted state.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from ..db.database import now_ms
from ..domain import Message, MessageType
from ..models import MessageIn, MessagePatch
from ..types import MessageInput, UserIdentity
from .llm import stream_completion
from .sse import SseParser
from .store import MessageNotFound, SessionNotFound, UserStoreProtocol

DEFAULT_HOT_TTL_S = 300.0
DEFAULT_SSE_HEARTBEAT_S = 15.0

# Buffer per SSE subscriber (full-snapshot events); on overflow drop-oldest, see _put
_SUBSCRIBER_QUEUE_MAX = 8


def _render_toolcall(a: dict[str, Any]) -> str:
    # Arguments are JSON string literals: store literal "\n" as real line breaks
    return f"{a['name'] or 'tool'}({a['args']})".replace("\\n", "\n")


def _render_toolresult(a: dict[str, Any]) -> str:
    text = f"{a['name']}: {a['result']}" if a["name"] else a["result"]
    return text.replace("\\n", "\n")


def _to_message_input(m: Message) -> MessageInput:
    return {"role": m.role, "type": m.type, "text": m.text, "in_context": m.in_context, "created_at": m.ts}


class _StreamAccumulator:
    """Collects the LLM stream block-wise into live messages (id=None; ts=0 = open block).

    A type change in the chunk stream closes the previously open block (ts becomes the
    block's completion timestamp).
    """

    def __init__(self, msgs: list[Message]) -> None:
        self._msgs = msgs
        self.block_msgs: list[Message] = []  # Live-Messages in Stream-Reihenfolge (Refs in msgs)
        self.tool_acc: dict[tuple[str, int], dict[str, Any]] = {}
        self._last_kind: tuple[str, int | None] | None = None
        self._last_ts = 0
        self.chunks: list[dict[str, Any]] = []  # fragments fed since the last drain_chunks()

    def drain_chunks(self) -> list[dict[str, Any]]:
        out = self.chunks
        self.chunks = []
        return out

    def _open_block(self) -> Message | None:
        return self.block_msgs[-1] if self.block_msgs and self.block_msgs[-1].ts == 0 else None

    def next_ts(self) -> int:
        self._last_ts = max(now_ms(), self._last_ts + 1)
        return self._last_ts

    def touch(self, kind: MessageType, idx: int | None = None) -> None:
        # Type change in the chunk stream: the previously active block is complete
        if self._last_kind is not None and self._last_kind != (kind, idx):
            for m in self.block_msgs:
                if m.ts == 0:
                    m.ts = self.next_ts()
        self._last_kind = (kind, idx)

    def live(self, kind: MessageType) -> Message:
        m = Message(id=None, role="assistant", type=kind, text="", in_context=kind != "reasoning")
        self._msgs.append(m)
        self.block_msgs.append(m)
        return m

    def text_block(self, kind: MessageType) -> Message:
        if self.block_msgs and self.block_msgs[-1].type == kind and self.block_msgs[-1].ts == 0:
            return self.block_msgs[-1]
        return self.live(kind)

    def tool_block(self, kind: MessageType, idx: int) -> dict[str, Any]:
        a = self.tool_acc.get((kind, idx))
        # idx restarts at 0 per assistant round: only a closed block
        # (ts != 0) may open a new round on the same (kind, idx)
        if a is None or a["msg"].ts != 0:
            m = self.live(kind)
            a = {"kind": kind, "name": "", "args": "", "result": "", "msg": m}
            self.tool_acc[(kind, idx)] = a
        return a

    def sync_tool(self, a: dict[str, Any]) -> None:
        a["msg"].text = _render_toolcall(a) if a["kind"] == "toolcall" else _render_toolresult(a)

    def _feed_text(self, kind: MessageType, frag: str) -> None:
        self.touch(kind)
        prev = self._open_block()
        m = self.text_block(kind)
        m.text += frag
        # Only the fragment is published (append) - not the whole block
        self.chunks.append({"kind": kind, "text": frag, "append": True, "new_block": m is not prev})

    def _feed_tool(self, kind: MessageType, idx: int, mutate: Callable[[dict[str, Any]], None]) -> None:
        self.touch(kind, idx)
        prev = self._open_block()
        a = self.tool_block(kind, idx)
        mutate(a)
        self.sync_tool(a)
        # Tool blocks are rendered server-side: full text of the block (replace), so the
        # client does not have to duplicate rendering
        self.chunks.append({"kind": kind, "text": a["msg"].text, "append": False, "new_block": a["msg"] is not prev})

    def feed_event(self, j: dict[str, Any]) -> str | None:
        """Feeds one parsed SSE event of the LLM stream into the blocks. Returns the
        error message if the event carries an ``error``, else None. The fed fragments
        land in ``self.chunks`` (see drain_chunks)."""
        if j.get("error"):
            return str(j["error"])
        choices = j.get("choices") or [{}]
        delta = choices[0].get("delta") or {}
        reasoning = delta.get("reasoning_content")
        if reasoning is None:
            reasoning = delta.get("reasoning")
        if reasoning:
            self._feed_text("reasoning", reasoning)
        if delta.get("content"):
            self._feed_text("message", delta["content"])
        for tc in delta.get("tool_calls") or []:
            idx = tc.get("index")
            if idx is None:
                idx = sum(1 for m in self.block_msgs if m.type == "toolcall")
            fn = tc.get("function") or {}

            def _mut_tc(a: dict[str, Any], fn: dict[str, Any] = fn) -> None:
                a["name"] += fn.get("name") or ""
                a["args"] += fn.get("arguments") or ""

            self._feed_tool("toolcall", idx, _mut_tc)
        for tr in delta.get("tool_results") or []:
            idx = tr.get("index")
            if idx is None:
                idx = sum(1 for m in self.block_msgs if m.type == "toolresult")
            if tr.get("signal"):
                # Signal chunk from the LLM server (e.g. "toolcall_done"): closes the
                # open block, but carries no toolresult content
                self.touch("toolresult", idx)
                continue
            fn = tr.get("function") or {}

            def _mut(a: dict[str, Any], tr: dict[str, Any] = tr, fn: dict[str, Any] = fn) -> None:
                a["name"] += tr.get("name") or fn.get("name") or ""
                a["result"] += (
                    tr.get("result") or tr.get("content") or tr.get("output") or tr.get("text")
                    or fn.get("result") or fn.get("arguments") or ""
                )

            self._feed_tool("toolresult", idx, _mut)
        return None

    def closed_unpersisted(self) -> list[Message]:
        """Completed, not yet persisted blocks (one DB open per batch)."""
        return [m for m in self.block_msgs if m.ts != 0 and m.id is None and m.text]

    def close_open_blocks(self) -> None:
        for m in self.block_msgs:
            if m.ts == 0:
                m.ts = self.next_ts()

    def unpersisted(self) -> list[Message]:
        return [m for m in self.block_msgs if m.id is None and m.text]


class _SessionState:
    """In-memory state of a hot session (source of truth while hot)."""

    def __init__(self, messages: list[Message]) -> None:
        self.messages = messages
        self.seq = 0
        self.lock = asyncio.Lock()
        self.subscribers: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self.generation: asyncio.Event | None = None  # abort event of the running generation
        self.last_touch = time.monotonic()


class _GenerationRun:
    """One running generation: LLM stream -> _StreamAccumulator -> persisted blocks +
    SSE publish. Only completed blocks are persisted (one DB open per block completion
    plus one at the end); the open block is discarded on abort/error (removed from
    memory, never persisted)."""

    def __init__(
        self,
        store: UserStoreProtocol,
        user: UserIdentity,
        sid: str,
        state: _SessionState,
        abort: asyncio.Event,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        settings: dict[str, bool] | None,
        publish: Callable[[_SessionState], None],
        publish_chunks: Callable[[_SessionState, list[dict[str, Any]]], None],
        publish_finalized: Callable[[_SessionState, list[dict[str, Any]]], None],
        read_timeout_s: float | None = None,
    ) -> None:
        self._store = store
        self._user = user
        self._sid = sid
        self._state = state
        self._abort = abort
        self._base_url = base_url
        self._api_key = api_key
        self._payload = payload
        self._settings = settings
        self._publish_finalized = publish_finalized
        self._read_timeout_s = read_timeout_s
        self._publish = publish
        self._publish_chunks = publish_chunks
        self.acc = _StreamAccumulator(state.messages)
        self.error: str | None = None

    async def run(self) -> None:
        parser = SseParser()
        try:
            # Existence is checked via _hot at start; the generating flag is set
            # atomically by the caller (try_start_generating)
            async for chunk in stream_completion(self._base_url, self._api_key, self._payload, settings=self._settings, abort=self._abort, read_timeout_s=self._read_timeout_s):
                if self._abort.is_set():
                    break
                for j in parser.feed(chunk):
                    err = self.acc.feed_event(j)
                    if err is not None:
                        self.error = err
                        break
                await self._persist_closed()
                # Publish only the new fragments (chunk event), not the whole state
                frags = self.acc.drain_chunks()
                if frags:
                    self._state.seq += 1
                    self._publish_chunks(self._state, frags)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the error is persisted as a system message
            # str(httpx.ReadTimeout()) is empty - without the fallback error='' would be
            # falsy and no error message persisted
            self.error = self.error or str(exc) or f"LLM-Stream fehlgeschlagen ({type(exc).__name__})"
        finally:
            await self._final_flush()

    async def _persist_closed(self) -> None:
        """Persists completed blocks immediately (on type change in the stream).
        The open block is never written. Exactly one DB open per batch."""
        closed = self.acc.closed_unpersisted()
        if not closed:
            return
        stored = await self._store.add_messages(self._user, self._sid, [_to_message_input(m) for m in closed])
        for m, s in zip(closed, stored):
            m.id = s.id
            m.ts = s.ts
        # Announce per-bubble finalize: push id/ts of the persisted blocks
        self._state.seq += 1
        self._publish_finalized(self._state, [{"id": m.id, "ts": m.ts, "kind": m.type} for m in closed])

    async def _final_flush(self) -> None:
        """A single DB open at stream end: on normal end the last open block is completed
        and persisted; on abort/error the discarded live messages are removed from memory.
        Plus an error system message (if error) and generating=0."""
        state = self._state
        msgs = state.messages
        discard_open = self._abort.is_set() or self.error is not None
        targets: list[Message] = []
        rows: list[MessageInput] = []
        if not discard_open:
            self.acc.close_open_blocks()
            targets = self.acc.unpersisted()
            rows = [_to_message_input(m) for m in targets]
        stored = await self._store.finalize_generation(self._user, self._sid, rows, self.error)
        if discard_open:
            state.messages[:] = [m for m in msgs if m.id is not None]
        for m, s in zip(targets, stored[: len(targets)]):
            m.id = s.id
            m.ts = s.ts
        for s in stored[len(targets):]:  # adopt the error system message
            state.messages.append(s)
        state.seq += 1
        self._publish(state)


class MessageService:
    """In-Memory-Message-Store + Schreib-Funnel + Persistenz-Orchestrierung."""

    def __init__(self, store: UserStoreProtocol, hot_ttl_s: float = DEFAULT_HOT_TTL_S, sse_heartbeat_s: float = DEFAULT_SSE_HEARTBEAT_S) -> None:
        self._store = store
        self._hot_ttl_s = hot_ttl_s
        self._sse_heartbeat_s = sse_heartbeat_s
        self._sessions: dict[str, _SessionState] = {}
        self._abort_requested: set[str] = set()
        # Strong references to running background tasks, so the GC does not kill them
        self._tasks: set[asyncio.Task[None]] = set()

    @staticmethod
    def _key(user: UserIdentity, sid: str) -> str:
        return f"{user['uid']}:{sid}"

    # --- Hot-State-Lifecycle ---

    def _evict_idle(self) -> None:
        """Evict hot sessions without a running generation, without subscribers and with an
        expired TTL."""
        now = time.monotonic()
        stale = [
            key
            for key, st in self._sessions.items()
            if st.generation is None and not st.subscribers and now - st.last_touch > self._hot_ttl_s
        ]
        for key in stale:
            del self._sessions[key]

    async def _hot(self, user: UserIdentity, sid: str) -> _SessionState:
        """Return the hot state; on first touch load it from the store (DB = truth at rest)."""
        self._evict_idle()
        key = self._key(user, sid)
        state = self._sessions.get(key)
        if state is None:
            detail = await self._store.get_session_detail(user, sid)
            if detail is None:
                raise SessionNotFound(sid)
            _session, messages, _session_settings = detail
            state = _SessionState(messages)
            self._sessions[key] = state
        state.last_touch = time.monotonic()
        return state

    def _state_event(self, state: _SessionState) -> dict[str, Any]:
        return {"type": "state", "seq": state.seq, "messages": [m.model_dump() for m in state.messages]}

    @staticmethod
    def _put(q: asyncio.Queue[dict[str, Any] | None], item: dict[str, Any] | None) -> None:
        """Put into the bounded subscriber queue; on overflow discard the oldest state event
        (full snapshot: the newest is enough, the client merges by seq).
        The None sentinel ('done') is never discarded."""
        try:
            q.put_nowait(item)
            return
        except asyncio.QueueFull:
            rest: list[dict[str, Any] | None] = []
            dropped = False
            while not q.empty():
                old = q.get_nowait()
                if old is not None and not dropped:
                    dropped = True
                else:
                    rest.append(old)
            for old in rest:
                q.put_nowait(old)
            q.put_nowait(item)

    def _publish(self, state: _SessionState) -> None:
        """Publish the current in-memory state as a versioned state event to all SSE subscribers."""
        state.last_touch = time.monotonic()
        ev = self._state_event(state)
        for q in state.subscribers:
            self._put(q, ev)

    def _publish_chunks(self, state: _SessionState, chunks: list[dict[str, Any]]) -> None:
        """Publish only the new stream fragments as a chunk event (append-only)."""
        state.last_touch = time.monotonic()
        ev = {"type": "chunk", "seq": state.seq, "chunks": chunks}
        for q in state.subscribers:
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                # A discarded append chunk would corrupt the client state ->
                # on overflow full snapshot instead of chunk (self-healing via seq merge)
                self._put(q, self._state_event(state))

    def _publish_finalized(self, state: _SessionState, blocks: list[dict[str, Any]]) -> None:
        """Publish completed (persisted) blocks as a finalized event: the client assigns
        id/ts to the live bubbles immediately instead of waiting for the next state snapshot.
        On queue overflow full snapshot (self-healing via seq merge)."""
        state.last_touch = time.monotonic()
        ev = {"type": "finalized", "seq": state.seq, "blocks": blocks}
        for q in state.subscribers:
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                self._put(q, self._state_event(state))

    # --- Status / Abort ---

    def is_running(self, user: UserIdentity, sid: str) -> bool:
        state = self._sessions.get(self._key(user, sid))
        return state is not None and state.generation is not None

    def request_abort(self, user: UserIdentity, sid: str) -> bool:
        state = self._sessions.get(self._key(user, sid))
        if state is not None and state.generation is not None:
            state.generation.set()
            return True
        # The generation may not have registered its event yet (race right after POST /api/chat)
        self._abort_requested.add(self._key(user, sid))
        return False

    def forget_abort_if_idle(self, user: UserIdentity, sid: str) -> None:
        """Discard the abort request when no generation is running (stale generating flag
        after a server restart): a later-started generation of the same session must not
        be aborted immediately by the old request."""
        if not self.is_running(user, sid):
            self._abort_requested.discard(self._key(user, sid))

    # --- write funnel: mutations (memory first, then persist, then publish) ---

    async def add_message(self, user: UserIdentity, sid: str, msg: MessageIn) -> Message:
        state = await self._hot(user, sid)
        async with state.lock:
            live = Message(
                id=None, role=msg.role, type=msg.type, text=msg.text,
                in_context=msg.in_context, attachments=msg.attachments, ts=0,
            )
            state.messages.append(live)
            try:
                stored = await self._store.add_message(user, sid, msg.model_dump())
            except Exception:
                state.messages.remove(live)
                raise
            live.id = stored.id
            live.ts = stored.ts
            state.seq += 1
            self._publish(state)
            return stored

    async def update_message(self, user: UserIdentity, sid: str, mid: int, patch: MessagePatch) -> Message:
        state = await self._hot(user, sid)
        async with state.lock:
            idx = next((i for i, m in enumerate(state.messages) if m.id == mid), None)
            if idx is None:
                raise MessageNotFound(mid)
            m = state.messages[idx]
            backup = m.model_copy()
            if patch.in_context is not None:
                m.in_context = patch.in_context
            if patch.text is not None:
                m.text = patch.text
            if patch.attachments is not None:
                m.attachments = patch.attachments
            try:
                stored = await self._store.update_message(user, sid, mid, patch.model_dump(exclude_none=True))
            except Exception:
                state.messages[idx] = backup
                raise
            state.messages[idx] = stored
            state.seq += 1
            self._publish(state)
            return stored

    async def delete_message(self, user: UserIdentity, sid: str, mid: int) -> None:
        state = await self._hot(user, sid)
        async with state.lock:
            idx = next((i for i, m in enumerate(state.messages) if m.id == mid), None)
            if idx is None:
                raise MessageNotFound(mid)
            removed = state.messages.pop(idx)
            try:
                await self._store.delete_message(user, sid, mid)
            except Exception:
                state.messages.insert(idx, removed)
                raise
            state.seq += 1
            self._publish(state)

    async def delete_messages_after(self, user: UserIdentity, sid: str, mid: int) -> None:
        state = await self._hot(user, sid)
        async with state.lock:
            idx = next((i for i, m in enumerate(state.messages) if m.id == mid), None)
            if idx is None:
                raise MessageNotFound(mid)
            removed = state.messages[idx + 1 :]
            del state.messages[idx + 1 :]
            try:
                await self._store.delete_messages_after(user, sid, mid)
            except Exception:
                state.messages.extend(removed)
                raise
            state.seq += 1
            self._publish(state)

    # --- Start / run of the generation ---

    async def start_generation(
        self,
        user: UserIdentity,
        sid: str,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        settings: dict[str, bool] | None = None,
        read_timeout_s: float | None = None,
    ) -> str:
        """Create the hot state and start the generation as a background task.

        Returns: "ok" (task started) | "busy" (a generation is already running) |
        "missing" (session unknown). The generating flag is set atomically under the
        session lock (TOCTOU-free with parallel POSTs). A stale flag (e.g. server restart
        mid-generation) is healed: under the lock no task can be running when
        generation=None, so a set DB flag is stale.
        """
        state = await self._hot(user, sid)  # SessionNotFound -> router maps to 404
        key = self._key(user, sid)
        async with state.lock:
            if state.generation is not None:
                return "busy"
            status = await self._store.try_start_generating(user, sid)
            if status == "busy":
                await self._store.set_generating(user, sid, False)
                status = await self._store.try_start_generating(user, sid)
            if status != "ok":
                return status
            abort = asyncio.Event()
            state.generation = abort
            if key in self._abort_requested:
                self._abort_requested.discard(key)
                abort.set()
            task = asyncio.create_task(self._run_task(user, sid, key, state, abort, base_url, api_key, payload, settings, read_timeout_s))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return "ok"

    async def generate(
        self,
        user: UserIdentity,
        sid: str,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        settings: dict[str, bool] | None = None,
        read_timeout_s: float | None = None,
    ) -> None:
        """Direct run without task registration (tests). Unknown session = no-op."""
        try:
            state = await self._hot(user, sid)
        except SessionNotFound:
            return
        key = self._key(user, sid)
        abort = asyncio.Event()
        state.generation = abort
        if key in self._abort_requested:
            self._abort_requested.discard(key)
            abort.set()
        try:
            await self._generate(user, sid, state, abort, base_url, api_key, payload, settings, read_timeout_s)
        finally:
            state.generation = None
            self._finish(key, state)

    async def _run_task(
        self,
        user: UserIdentity,
        sid: str,
        key: str,
        state: _SessionState,
        abort: asyncio.Event,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        settings: dict[str, bool] | None,
        read_timeout_s: float | None = None,
    ) -> None:
        try:
            await self._generate(user, sid, state, abort, base_url, api_key, payload, settings, read_timeout_s)
        finally:
            state.generation = None
            self._finish(key, state)

    def _finish(self, key: str, state: _SessionState) -> None:
        self._abort_requested.discard(key)
        # None sentinel -> stream() sends 'done' and ends the SSE stream
        for q in state.subscribers:
            self._put(q, None)

    # --- SSE stream to the frontend ---

    async def manifest(self, user: UserIdentity, sid: str) -> dict[str, Any] | None:
        """Lightweight sync manifest of a session: session flags + (id, ts, generating) per
        persisted message. The open live block of a running generation additionally appears
        as ``{id: null, ts: 0, generating: true}`` (never persisted)."""
        session = await self._store.get_session(user, sid)
        if session is None:
            return None
        metas = await self._store.list_message_meta(user, sid)
        messages: list[dict[str, Any]] = [{"id": mid, "ts": ts, "generating": False} for mid, ts in metas]
        state = self._sessions.get(self._key(user, sid))
        if state is not None and state.generation is not None:
            if any(m.id is None for m in state.messages):
                messages.append({"id": None, "ts": 0, "generating": True})
        return {
            "id": session.id,
            "name": session.name,
            "ts": session.ts,
            "generating": session.generating,
            "messages": messages,
        }

    def live_message(self, user: UserIdentity, sid: str) -> tuple[int, Message] | None:
        """Current open stream block (id=None) with seq - poll fallback when the client has
        no SSE stream open. None when the session is not hot/generating."""
        state = self._sessions.get(self._key(user, sid))
        if state is None or state.generation is None:
            return None
        open_blocks = [m for m in state.messages if m.id is None]
        if not open_blocks:
            return None
        return state.seq, open_blocks[-1]

    async def _heartbeat(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        """Regularly put ping events into the subscriber queue while the stream is open:
        keeps the SSE connection alive through proxies/NATs when the generation delivers no
        chunks for a while. On a full queue the ping is discarded - a heartbeat must never
        displace a real event."""
        while True:
            await asyncio.sleep(self._sse_heartbeat_s)
            try:
                q.put_nowait({"type": "ping"})
            except asyncio.QueueFull:
                pass

    async def stream(self, user: UserIdentity, sid: str) -> AsyncIterator[dict[str, Any]]:
        """SSE event stream of a session from the in-memory state.

        ``state`` (seq + full message list incl. live messages with id=null - on connect
        and on mutations), ``chunk`` (only the new stream fragments during generation),
        ``finalized`` (id/ts of completed, persisted blocks on block close - the client
        assigns id/ts to the live bubbles immediately), ``ping`` (heartbeat without seq,
        liveness only - keeps the connection open through proxy idle timeouts),
        ``done`` (generation finished), ``idle`` (session not hot / no running generation -
        client falls back to the manifest).
        """
        state = self._sessions.get(self._key(user, sid))
        if state is None or state.generation is None:
            yield {"type": "idle"}
            return
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_MAX)
        state.subscribers.add(q)
        state.last_touch = time.monotonic()
        hb = asyncio.create_task(self._heartbeat(q)) if self._sse_heartbeat_s > 0 else None
        try:
            yield self._state_event(state)
            while True:
                ev = await q.get()
                if ev is None:
                    yield {"type": "done"}
                    return
                yield ev
        finally:
            state.subscribers.discard(q)
            if hb is not None:
                hb.cancel()
                try:
                    await hb
                except asyncio.CancelledError:
                    pass

    # --- Generierungs-Loop ---

    async def _generate(
        self,
        user: UserIdentity,
        sid: str,
        state: _SessionState,
        abort: asyncio.Event,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        settings: dict[str, bool] | None,
        read_timeout_s: float | None = None,
    ) -> None:
        """Streams a chat completion into the in-memory state (live messages with id=None,
        SSE source) and persists completed blocks write-through via the store.

        Runs as an asyncio task independent of the client's HTTP connection. Only
        completed blocks are written (one DB open per block completion plus one at the
        end); the open block stays in memory and is discarded on abort/error (removed
        from memory, never persisted).
        """
        run = _GenerationRun(self._store, user, sid, state, abort, base_url, api_key, payload, settings, publish=self._publish, publish_chunks=self._publish_chunks, publish_finalized=self._publish_finalized, read_timeout_s=read_timeout_s)
        await run.run()
