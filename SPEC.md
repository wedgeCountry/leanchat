# LeanChat – Specification

A lean, standalone chat interface for OpenAI-compatible endpoints. An alternative to OpenWebUI, deliberately kept minimalist.

## 1. Goals and non-goals

**Goals**

- Lean chat frontend (static ES modules without a build step) with a FastAPI backend and encrypted per-user SQLite files (see docs/architecture.md)
- Server-side generation against OpenAI-compatible endpoints (`/v1/chat/completions`, SSE); the client polls the persisted state
- Elegant, minimalist design with light and dark theme (default: light)
- Sessions with clear, minimal interaction options

**Non-goals**

- Multi-user management, admin UI, model browsing, prompt libraries, RAG, plugins

## 2. Layout

### 2.1 Header (narrow)

- Left: icon to expand/collapse the side panel (hamburger/panel icon)
- Center: app title / name of the active session (optional)
- Right: burger menu with:
  - **Settings** – opens the settings dialog
  - **Logout** – clears local state (API key, sessions) and confirms

### 2.2 Side panel (collapsible)

- On app start (first time and after refresh) the side panel is collapsed; if no session exists yet, a new session is created and opened automatically
- List of sessions as chronologically sorted tiles (newest first)
  - **Plus icon**: attach file (file dialog; the raw file is uploaded to the server, read/decoded server-side and embedded as text/image content in the LLM request)
- Each session tile contains:
  - Session name (click: open session)
  - Pen icon: edit name inline (Enter confirms, Esc cancels)
  - Trash icon: delete session (with confirmation)
- At the bottom edge resp. in the panel: **X icon** to abort a running generation process (only active while streaming)

### 2.3 Main panel (chat)

- Narrow, chat-focused surface
- Message bubbles: assistant left, user right (system messages neutral/centered or left with label)
- Bottom: input area (chat composer) with:
  - Multi-line text field (Enter sends, Shift+Enter = line break)
  - **Send button** (arrow icon)
  - **Plus icon**: attach file (file dialog; the raw file is uploaded to the server, read/decoded server-side and embedded as text/image content in the LLM request)
  - **Camera icon**: take a photo (`<input type="file" accept="image/*" capture="environment">`, primarily for mobile devices)
  - **Microphone icon**: dictate a message (Web Speech API `SpeechRecognition`, if available; otherwise hidden/disabled)
  - **X icon** (replaces the send button during streaming): abort the current generation
  - **Draft per session**: the unsent composer text is persisted per session in `localStorage` (`leanchat.drafts`) — switching sessions loads the draft of the target session (no transfer to the other session), returning restores your own draft, sending clears the session's draft; deleting a session removes its draft
- Speech (STT/TTS) interplay: while playback is running (speaker button of a bubble), recording is suppressed; if playback starts during a recording, the recording stops (buffer discarded); **Send** stops the recording, clears the chat line and discards the recording buffer; clicking the speaker button again stops playback

### 2.4 Embed mode

- `?embed=1` on `/` or `/s/<id>`: class `embed` on `<html>` hides header and side panel (`app/static/js/embed.js`, `app/static/css/base.css`) – only the main panel (chat) and composer remain visible, for embedding into other apps (WebView/iframe)
- Server-side, these app pages get no `X-Frame-Options: DENY`, CSP with `frame-ancestors *` (`app/main.py`); `/api/*` stays DENY unchanged

## 3. Message bubbles

Properties per bubble:

| Property | Description |
| --- | --- |
| Text | message content, simple Markdown formatting optional for Markdown |
| Role | `user`, `assistant`, `system` |
| Type | `message`, `toolcall`, `reasoning` (thinking), `toolresult` (tool result) |
| Sorting | chronological by timestamp (ms resolution: each stream block gets its completion timestamp as `created_at` on type switch in the LLM stream); on ties by turn (each user message opens a new turn); within a turn: reasoning/toolcall/toolresult before the final assistant message, toolcall before toolresult, otherwise insertion order (id) |
| Three-stage expandable | toggle in the header row cycles: `normal` (max. 10 **rendered GUI lines** via CSS line-clamp, rest behind `[...]`), `full` (complete text), `collapsed` (exactly **1 rendered GUI line**, even for long wrapped lines); default: `message` = normal, all other types (`reasoning`, `toolcall`, tool results) = collapsed; in `full` mode a collapse button sits at the bottom right of the bubble and switches directly to `collapsed`. If the bubble in `normal` is not truncated (neither cut by CSS line-clamp nor with `[...]`), `full` is identical to `normal` — toggle and tap then jump directly from `normal` to `collapsed`; from `collapsed` it always goes to `normal`. In minimalism mode on touch devices, a **single tap** on the bubble cycles instead (`normal` → `full` → `collapsed` → `normal`, or for an untruncated bubble `normal` → `collapsed` → `normal`, scroll gestures excluded); on touch there are two menus: **long press** opens the native system menu (incl. text selection), **double tap** opens the app context menu as its own action (without mode switch; tap/double-tap on another bubble closes the open menu) |
| Minimum line count | bubbles keep a minimum height so short messages don't make the layout jump |
| Copy | copy icon copies the content to the clipboard (`navigator.clipboard`; on failure an error message) |
| Text selection | normal text selection (drag/long press) stays native; **select-all** within a bubble, however, selects only the bubble text, not the whole app (`initBubbleSelectAll` in `app/static/js/chat.js`: Ctrl/Cmd+A and the `selectall` event are `preventDefault`-ed to the bubble; the native "select all" of the Android system menu/WebView does not fire a reliably cancelable `selectall` event but sets a document-wide selection, which is re-restricted in `selectionchange` to the bubble last touched via pointerdown); in input fields (composer, overlays) the field's native select-all is preserved |
| Edit | pen icon only on the last user message: overlay modal in user-bubble style, wider/standardized (textarea plus **Send** and **Cancel** buttons; Enter sends, Esc cancels); on send the message is updated via `PATCH`, all messages after it are deleted via `DELETE /api/sessions/{id}/messages/after/{mid}` and the answer is regenerated; cancel changes nothing |
| Resend | refresh icon only on the last user message: same as **edit without text change** – the message is re-sent unchanged via `PATCH`, all messages after it are deleted and the answer is regenerated |
| Read aloud | audio icon: read aloud via `speechSynthesis`/voice companion, clicking again stops playback (without an error message); playback stops a running recording and suppresses recording start. In minimalism mode, a **double tap/click** on a bubble or the **Esc key** stops the running playback instead (then no context menu, no expand switch); the single tap/click remains a pure expand switch, double tap without running playback still only opens the context menu |
| Context checkbox | top right on all bubble types except `reasoning` (so also `toolcall`/`toolresult`); determines whether the message is included in the `messages` array of the next request |
| Delete | trash icon removes the message from the session |

Rendering by type:

- **message**: normal bubble with text
- **reasoning/thinking**: plainer, dimmed style, label "Thinking", optionally included in the `reasoning` field resp. not sent
- **toolcall**: monospace, shows tool name and arguments (if provided by the endpoint)
- **toolresult**: monospace, shows the tool result (`name: result`, if name provided), starts collapsed
- for `toolcall`/`toolresult`, literal `\n` (from JSON string literals) are rendered as real line breaks and count towards truncation (`collapsed` = 1 line + `[...]`)

## 4. Generation and progress

- Generation runs **server-side** in a background task (`POST /api/chat` → `202`); the session field `generating` signals the running state. Persistence is **block-wise, not chunk-wise**: the per-user DB is not decrypted per chunk — a block is only written as its own message row once it is complete in the stream (type switch or stream end; one DB open per block plus one final); the open block stays in memory and is discarded on abort/error
- The client receives live data **exclusively via the service layer**: SSE stream `GET /api/chat/stream/{sid}` from the in-memory state of the MessageService — initial `state` full snapshot (seq + full message list, live messages with `id: null`) and on mutations, during generation only `chunk` events with the new fragments per chunk, then `done`/`idle`; rendered as a live overlay. All mutations run server-side as a write funnel through the service (memory first, then persisted — write-through). Additionally the client polls **only while the active session is generating**, lightweight: `GET /api/sessions/{sid}/manifest` (`(id, ts, generating)` per message, live block as `generating: true`), only divergent messages are re-fetched individually via `GET /api/sessions/{sid}/messages/{mid}`; without an SSE stream the live block via `GET /api/sessions/{sid}/messages/generating`. The full state (`GET /api/sessions/{id}`) is fetched only on session switch/first load — the poll remains the source of truth and overwrites the overlay (live in the foreground, immediately after app switch/re-attach via `visibilitychange`/`pageshow`). Details: `docs/bandwidth_efficient_sync.md`
- Client-side mutations (send, edit/resend, delete, context checkbox) are applied locally to the cached history of the active session after a successful endpoint response (keyed by message id, `state.messages` in `state.js`); the session detail is only loaded on session switch and via poll. Exception send: your own message is rendered optimistically immediately as a live message (`id: null`) and the composer is cleared before upload/persist/`POST /api/chat` complete; after the server response the live message is replaced by the persisted one, on error rollback (text + attachments back into the composer), and the session list is reloaded in parallel with the generation — the poll remains the source of truth and overwrites the local state
- `delta.content` lands in the assistant message, `delta.reasoning_content` / `reasoning` in a separate thinking bubble, `tool_calls` as toolcall bubbles, `tool_results` as toolresult bubbles — persisted server-side; **each block sequence in the stream (e.g. reasoning → toolcall → toolresult → message → reasoning → …) gets its own message row** (no accumulation across the stream), with completion timestamp (ms) on type switch resp. at stream end; a `tool_results` item with a `signal` field (e.g. `"toolcall_done"`) is a pure signal from the LLM server: it closes the open block (toolcall bubble becomes visible before the tool result) but creates no own toolresult row
- Display settings (`show_reasoning`, `show_tool_output`) are pure client render settings (`visibility.js`): the LLM response stream is never filtered server-side and reasoning/toolcalls/toolresults are always persisted — disabled display does not delete anything from the DB, re-enabling shows the persisted bubbles immediately again
- The chat history is built **server-side from the session DB** (`build_llm_context`, `LlmContext`): system prompt first, then messages in order; tool calls as an `assistant` message with `tool_calls`, tool results as paired `tool` messages (`tool_call_id`) — so the model can distinguish tool calls from normal text; messages with `in_context=false` (e.g. reasoning, errors) are not sent. **All tool calls of a group (e.g. parallel tool calls of a deep-research step) land in a single `assistant` message, directly followed by their `tool` messages; incomplete pairs (tool call without tool result, e.g. deselected via the context checkbox) are discarded entirely**, so the request stays valid against strict LLM servers (otherwise 422 or the model never sees the tool results). Two more 422 traps of strict servers are avoided: pure tool_call messages send `content: ""` (empty string instead of null/missing field — every Pydantic model does this), and the tool_calls are merged into an immediately preceding assistant content message (no two `assistant` messages in a row)
- Empty system prompt: no system bubble in the chat and no empty `system` message in the LLM request (otherwise HTTP 422 from the LLM) — also applies to whitespace-only; a session system message with identical text to the settings prompt is neither rendered nor sent twice
- During generation: subtle **progress indicator** (loading bar), driven by the server-side `generating` flag
- Abort via the X icon (header/side panel and composer) via `POST /api/chat/abort`: the abort event is raced against the upstream read in the generation task, the LLM connection is closed immediately (even if no more chunks arrive); the answer generated so far stays in the session
- Abort sets `generating` to 0 server-side — immediately in the endpoint when no generation task is running (stale flag, e.g. after a server restart mid-stream), otherwise in the task's final flush; a stale `generating` flag is also healed on the next `POST /api/chat` in the service under the session lock (no task can be running there) — the next start then doesn't return 409 forever, and the client does not persist an error bubble for 409 but attaches to the running stream; the client shows the abort button instead of the send button as long as the active session reports `generating=1` (also after reload)

## 5. Settings

Two tabs in the settings overlay:

- **General**: **Theme** (light/dark, default light, switched via CSS class and `prefers-color-scheme` as initial fallback), global **system prompt**, display switches (bubbles deletable/checkable/speaker, show system prompt/tool output/reasoning, file/image button, **keep keyboard open after sending**), speech (STT/TTS). `keep_keyboard_open` (default on) only acts on touch devices: the tap on send suppresses the focus switch to the button (`mousedown` default via `preventDefault` in `main.js`), the input field stays focused and the soft keyboard does not collapse; the `click` still fires normally
- **LLM**: grid of **model tiles** (`model-tile-<id>`) side by side plus a **new model** tile (`model-add-tile`). Click/tap on a tile sets it as **default** (radio + click do the same); the pen icon (`model-edit-btn-<id>`) resp. the add tile opens a modal with: **provider** (free label, optional), **host**, **port**, **base URL** (computed, readonly), **test connection**, **API key** (password field, stored server-side, write-only), **model**, plus **delete** (only when editing), **cancel**, **save**. The default tile lives in `user_settings.default_model_id` and is used by new sessions as long as the session does not set its own `model_id`.

Storage: server-side in the encrypted per-user SQLite (`user_settings`, `session_settings`, `llm_models`; `api_key` only in `llm_models` and never in API responses); only UI state (active panel, per-session composer drafts) lives in `localStorage`/`sessionStorage` (key `leanchat.*`).

LLM model endpoints (`app/routers/models.py`): `GET/POST /api/settings/models`, `GET/PUT/DELETE /api/settings/models/{id}`, `POST /api/settings/models/test` (optional `model_id` reference; explicit `base`/`api_key` in the body win over the tile resp. the server defaults; `model` only from the body — if missing, only reachability is checked and no model error is reported; SSRF validation as before). The test (`GET {base}/models`) distinguishes in `detail`: not reachable (connect/timeout), `HTTP 401` = API key invalid, `HTTP 403` = access denied, otherwise `HTTP <code>` (upstream body is never passed through), as well as "model not available" with the offered model list if the model is not listed in `/models`. The response also contains `models`: the list of offered model IDs — if the model field in the modal is empty and the test succeeds, the field becomes a dropdown (`model-model-select`) with exactly these options. The first tile created becomes the default automatically; deleting the default tile re-assigns `default_model_id` to a remaining tile (or clears it). When an existing DB is opened, old flat LLM keys (`base`/`host`/`port`/`model`/`api_key` from `user_settings`) are migrated once into a tile and removed (`q_migrate_legacy_llm_settings`).

Effective LLM connection for chat (`resolve_llm_connection` in `app/services/settings.py`): session `model_id` > user `default_model_id` > server defaults (`LEANCHAT_LLM_HOST/PORT/MODEL/API_KEY`); base URL of a tile: computed from host/port > stored `base` > server default. Invalid tile references (e.g. after deletion) fall back to the next level.

### Session settings (per session)

- Gear button at the top left of the chat panel (only visible with an active session) opens a modal in app style with: **system prompt** (textarea, overrides the global settings prompt for this session, empty = global prompt), **model** (select of all tiles; empty/"default" = the user's default tile), plus **save** and **cancel**
- Save: `PUT /api/sessions/{id}/settings` (table `session_settings`, key/value; empty string deletes the session prompt/model); load: `GET /api/sessions/{id}/settings` when opening the modal as well as via the session detail `GET /api/sessions/{id}` (field `settings`) on session switch; cancel/overlay click/Esc: close the modal without an API call (no changes); `model_id` must point to an existing tile (otherwise 422)
- The session system prompt is appended to the LLM request as the effective system prompt on the next `POST /api/chat` (override rule see section 4) and rendered as a system bubble at the top of the chat (when `show_system_prompt` is on); the session `model_id` together with `default_model_id` determines the effective LLM connection of the request

## 6. Design

- Elegant-minimalist: lots of whitespace, subtle grays, one accent color
- Light theme: white/light-gray backgrounds, dark text; dark theme: desaturated dark surfaces, light text
- Narrow typography (system-ui), small icons (inline SVG), rounded corners, subtle shadows
- Fully responsive; on mobile devices the side panel overlays the chat

## 7. Technical constraints

- FastAPI backend (`app/`) + static frontend (`app/static/`, ES modules without build tools)
- File uploads via multipart (`POST /api/sessions/{id}/attachments`), server-side processing
- OpenAI-compatible protocol: `POST {baseURL}/chat/completions`, `Authorization: Bearer {key}`
- Error handling: network/auth errors as a system bubble in the chat; if the LLM answers HTTP 422 (e.g. request body too large), a system bubble with a hint about the context checkbox is persisted (older messages can be deselected, `in_context=false`); a `toolresult` without a matching `toolcall` is discarded server-side so the request stays valid
- App state persisted server-side in the encrypted per-user DB
- SSRF protection: LLM target URLs are validated server-side (only http/https without credentials; private/loopback/reserved targets only with a loopback server or explicit opt-in `LEANCHAT_ALLOW_PRIVATE_LLM`); upstream error bodies are not passed to the client
- DoS limits: upload size (streamed reading), per-user attachment quota and `/api/*` request size are limited server-side (HTTP 413)
