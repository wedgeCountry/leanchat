# Bandwidth-Efficient Sync (Idle Tabs / Generation)

Problem: an open browser tab drained mobile data without interaction. The poll
(`pollOnce`, `app/static/js/chat.js`) ran every 1200 ms while **any** session had
`generating=1` and re-downloaded the **full message history** of the open session
(`GET /api/sessions/{id}`) each tick; SSE additionally published the full message
list per chunk during generation.

## Design

| Concern | Mechanism |
|---|---|
| Poll payload | Lightweight manifest `GET /api/sessions/{sid}/manifest` → per-message `{id, ts, generating}` plus the session flag. Only messages whose `ts` diverges from the client's copy are fetched individually (`GET /api/sessions/{sid}/messages/{mid}`); the client timestamp is actualized after each successful fetch. |
| Live generation | SSE emits chunk-only events (`{"type":"chunk","seq","chunks":[{kind,text,append,new_block}]}`); the client appends to the live bubble. A full `state` snapshot is sent only on (re)connect. Poll fallback `GET /api/sessions/{sid}/messages/generating` (replace semantics) runs only while no SSE stream is open. |
| Message-level `generating` | The manifest flags the in-flight open block as `{id: null, ts: 0, generating: true}` (derived from the hot in-memory state; no DB schema change). |
| Poll scope | The poll loop continues only while the **active** session is generating **or the last sync failed** (a failed manifest sync at `generating` 1->0 must not freeze the stale SSE view); otherwise a one-shot sync. Full history is still fetched once on session switch/reload. |
| Stream liveness | Server sends `ping` heartbeat events every `LEANCHAT_SSE_HEARTBEAT_S`/`TRIXIE_CHAT_SSE_HEARTBEAT_S` (default 15 s, 0 disables) while the stream is open, so proxies/NATs do not cut idle connections. The client watchdog (`SSE_WATCHDOG_MS` = 45 s without any SSE event) closes a silently dead socket; the same poll tick reopens the stream (full `state` on connect) or falls back to `messages/generating`. |
| Error/abort | `finalize_generation` writes the error system message and `generating=0` atomically; the final manifest sync surfaces the error (divergent id/ts) and drops the discarded live block (absent from the manifest). A stalled upstream (no bytes) is bounded by the LLM read timeout (`LEANCHAT_LLM_READ_TIMEOUT_S`/`TRIXIE_CHAT_LLM_READ_TIMEOUT_S`, default 300 s, 0 = off): the hung read raises `ReadTimeout`, the generation ends with an error system message instead of freezing mid-stream. |

## Wire protocol

- `GET /api/sessions/{sid}/manifest` → `SessionManifestOut {id, name, ts, generating, messages: [{id, ts, generating}]}`
- `GET /api/sessions/{sid}/messages/{mid}` → `MessageOut` (404 if not in session)
- `GET /api/sessions/{sid}/messages/generating` → `LiveMessageOut {seq, message}` (404 when idle)
- SSE `GET /api/chat/stream/{sid}`: `state` (full snapshot, on connect and on mutations), `chunk` (append-only fragments; `append:false` for tool blocks which are re-rendered server-side), `finalized` (`{id, ts, kind}` of blocks persisted at a type switch mid-stream, so the client can mark the live bubble as persisted immediately), `ping` (heartbeat, no seq, liveness only), `done` / `idle` as before. On subscriber-queue overflow a `chunk` is replaced by a full `state` event (self-healing; dropped append-chunks would corrupt the client). A `ping` never displaces a queued event (dropped on full queue).

## Client rules (`app/static/js/chat.js`)

- `applySseState`: `state` → full replace by seq; `chunk` → append/replace on the live tail bubble (new bubble on `new_block` or type change); `finalized` → assign `id`/`ts` to the matching trailing live bubbles (stream order); seq guard unchanged. `onmessage` routes `state`/`chunk`/`finalized` through `applySseState`.
- `syncFromManifest(sid, man)`: fetch only divergent ids, drop ids absent from the manifest, set `state.messagesSid`.
- `pollOnce`: full detail only when `state.messagesSid !== sid || state.messages.length === 0`; otherwise manifest sync. Poll loop condition: active session's `generating` flag, or an active session whose last sync failed. Watchdog: no SSE event for `SSE_WATCHDOG_MS` -> close socket (keep `sseState` for the seq-merge), reopen on the same tick. `ping` events only refresh liveness (`lastSseAt`), never change state.
- Session switch (`leanchat:session-selected`) triggers `pollOnce()` so opening a generating session resumes SSE + polling.

## Parity

`app/static/js/chat.js` is byte-identical in `leanchat` and `chat`; the backend
changes are ported to both repos (leanchat without the auth layer).
