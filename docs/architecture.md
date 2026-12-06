# Architecture & internal details

Technical reference for LeanChat: structure, storage layout, configuration/security and tests.
The human-readable project and usage documentation is in [README.md](../README.md), the functional specification in [SPEC.md](../SPEC.md).

## Architecture

```
app/                  FastAPI backend (uvicorn)
  main.py             App factory, routers, StaticFiles + middleware
                      (request-size limit for /api/*, security headers/CSP, HSTS on TLS)
  config.py           Configuration (Pydantic model with validation; env: LEANCHAT_DATA_DIR, LEANCHAT_SECRET, LEANCHAT_API_KEY, LEANCHAT_LLM_HOST, LEANCHAT_LLM_PORT)
  types.py            TypedDicts for internal dict data (DB rows, user identity, stream blocks)
  identity.py         Single-user identity: uid + DB key, derived from the server secret (no login)
  domain.py           Canonical domain models (Message/Session/Attachment) for memory, SSE, API and store mapping
  models.py           Pydantic API models (request/response), derived from domain.py
  deps.py             FastAPI dependencies (get_current_user returns the single-user identity)
  db/
    schema.sql        SQL schema of the single-user DB (own file, incl. user_settings, session_settings and llm_models)
    crypto.py         Fernet encryption/decryption
    database.py       Low-level persistence: encrypted single-user SQLite file (the only place with SQLite/crypto)
  routers/            sessions.py, settings.py, models.py (LLM model tiles), chat.py (server-side generation)
  services/chat.py    MessageService: single write funnel — holds the full in-memory message memory per hot session,
                      SSE live stream to the client (GET /api/chat/stream/{sid}), persists write-through via the store
  services/store.py   UserStoreProtocol (persistence gateway): the only DB access for routers/services
                      (SqliteUserStore = encrypted single-user SQLite file, wraps asyncio.to_thread)
  services/memory_store.py  InMemoryUserStore (test double)
  services/llm.py     LLM client (LlmClient: stream_completion with abort race, check_llm_connection)
  services/context.py LLM context from the session DB via app.models.LlmContext
                      (incl. tool calls as assistant/tool messages)
  services/sse.py     SSE parsing/serialization (parse_sse_data, parse_sse_buffer, SseParser, sse_event); the LLM stream is not filtered, all blocks are persisted (display settings act client-side)
  services/ssrf.py    LlmUrlValidator / validate_llm_base_url (SSRF protection for user-controlled LLM URLs)
  services/files.py   Upload processing (streamed reading with byte cap, quota, expansion)
app/static/               Frontend (static, no build step)
  index.html          lean shell with partial placeholders
  partials/           own HTML files: side-panel, chat-window,
                      settings-overlay, model-overlay, session-settings-overlay,
                      edit-overlay (loaded via js/html.js)
  css/                base.css, components.css, bubbles.css (variable-driven
                      bubble styling: role + collapsed/expanded/selected),
                      responsive.css
  js/                 ES modules: main, html, api, state, sessions, chat,
                      bubbles, attachments, settings, models, sessionSettings, theme, payload, util, icons
tests/
  test_*.py           Python unit tests (pytest + httpx TestClient)
  js/*.test.js        JS unit tests (node:test, no npm dependencies)
  e2e/                Playwright GUI tests of the user journey (+ mock LLM)
```

## Data storage

- Exactly one **encrypted SQLite file** (`data/users/<uid>.db.enc`, Fernet) with sessions, messages, the **`user_settings`** table (global server-side settings incl. `default_model_id`), the **`session_settings`** table (per-session settings incl. `model_id`) and the **`llm_models`** table (LLM model tiles with connection data; `api_key` is a secret and is never served via API). Old flat LLM keys (`base`/`host`/`port`/`model`/`api_key`) are migrated once into a tile when the DB is opened (`q_migrate_legacy_llm_settings`).
- The uid and the DB encryption key are derived from the **server secret** (`single_user_identity` in `app/identity.py`) — there is no local user table and **no login**: the app is single-user.
- The DB SQL schema lives in [`app/db/schema.sql`](../app/db/schema.sql); low-level access (SQLite/crypto) only in [`app/db/database.py`](../app/db/database.py), all calls above that go through the repository [`app/services/store.py`](../app/services/store.py).

## Configuration (.env)

On first start a **`.env`** is automatically created from the checked-in **`env-example`** (the `.env` itself is gitignored; the example file has no leading dot on purpose, so `.env*` ignore rules don't accidentally exclude it). All global variables live there: data root (`LEANCHAT_DATA_DIR`), database path (`LEANCHAT_USERS_DIR`), server secret (`LEANCHAT_SECRET`), LLM endpoint (`LEANCHAT_LLM_HOST`, `LEANCHAT_LLM_PORT`, `LEANCHAT_LLM_MODEL`, `LEANCHAT_API_KEY`), host/port (`LEANCHAT_HOST`, `LEANCHAT_PORT`). All variables are read in `app/config.py` (`AppConfig`) and live in the `.env`. Real system environment variables take precedence over the `.env`.

**Security/limits** (also in the `.env`, see `env-example`):

- **SSRF protection**: per-user configurable LLM URLs are validated server-side (`validate_llm_base_url`): only `http/https` without credentials; private/loopback/link-local/reserved targets (e.g. cloud metadata `169.254.169.254`) are blocked once the server does not bind to loopback — unless `LEANCHAT_ALLOW_PRIVATE_LLM=1`. Upstream error messages contain only the HTTP status, never the response body.
- **DoS limits**: uploads are read streamed with a byte cap (`LEANCHAT_MAX_UPLOAD_BYTES`, 413 on overflow), a per-user attachment quota applies (`LEANCHAT_MAX_USER_STORAGE_BYTES`), and `/api/*` requests are capped via Content-Length (`LEANCHAT_MAX_REQUEST_BYTES`, 413).
- **Headers**: every response carries CSP, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy` (exception: app pages with `?embed=1` allow framing, see **embed mode** in [features.md](features.md)); on TLS (`LEANCHAT_SSL_CERTFILE`) additionally HSTS.
- **Page-visit stack**: the server keeps a stack of visited pages (`LEANCHAT_VISIT_STACK_SIZE`, default 20). Since the app is an SPA, every in-app view (session) gets its own URL path (`/s/<id>`, served server-side as an SPA route): the client sets it via the History API (`pushState`/`popstate`) and additionally reports it to `POST /api/visits` — the back button thus also switches between the most recently visited sessions within the app, and the session ID is visible in the browser URL.

## Tests

```bash
python -m pytest                  # Python unit tests (API, DB, crypto, chat proxy, security)
npm test                          # JS unit tests (node:test)
python -m ruff check app tests    # Lint (CI job `lint`)
python -m mypy                    # Typecheck, strict (CI job `typecheck`)
python -m pytest -m e2e tests/e2e # GUI tests with Playwright (needs `playwright install chromium`)
```

### User-journey GUI test manually against a real LLM

The e2e test runs by default against the local mock LLM. The same test can be
run manually one to one against a real OpenAI-compatible LLM (opt-in, never
automatic):

```bash
export LEANCHAT_E2E_REAL_LLM=1
export LEANCHAT_E2E_LLM_BASE="https://api.openai.com/v1"
export LEANCHAT_E2E_API_KEY="sk-..."
python -m pytest -m e2e tests/e2e
```

Details see [e2e_real_llm.md](e2e_real_llm.md).

## Tech

- Backend: FastAPI + uvicorn, httpx (SSE client to the LLM), cryptography (Fernet), argon2-cffi (key derivation), SQLite (stdlib)
- Frontend: static HTML/CSS + vanilla JS as ES modules, no build tool
- OpenAI-compatible protocol: `POST {baseURL}/chat/completions`, `Authorization: Bearer {key}`, `stream: true`
- Supports `delta.content`, `delta.reasoning_content` and `delta.tool_calls`
