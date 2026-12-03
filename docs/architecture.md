# Architektur & interne Details

Technische Referenz für LeanChat: Aufbau, Speicherlayout, Konfiguration/Security und Tests.
Die menschenlesbare Projekt- und Bedienungsdokumentation liegt im [README.md](../README.md), die fachliche Spezifikation in [SPEC.md](../SPEC.md).

## Architecture

```
app/                  FastAPI backend (uvicorn)
  main.py             App-Factory, Router, StaticFiles + Middleware
                      (Request-Size-Limit fuer /api/*, Security-Header/CSP, HSTS bei TLS)
  config.py           Konfiguration (Pydantic-Model mit Validierung; Env: LEANCHAT_DATA_DIR, LEANCHAT_SECRET, LEANCHAT_API_KEY, LEANCHAT_LLM_HOST, LEANCHAT_LLM_PORT)
  types.py            TypedDicts fuer interne dict-Daten (DB-Zeilen, User-Identitaet, Stream-Bloecke)
  identity.py         Single-User-Identitaet: uid + DB-Schluessel, aus dem Server-Secret abgeleitet (kein Login)
  domain.py           Kanonische Domain-Models (Message/Session/Attachment) fuer Memory, SSE, API und Store-Mapping
  models.py           Pydantic-API-Models (Request/Response), abgeleitet von domain.py
  deps.py             FastAPI-Dependencies (get_current_user liefert die Single-User-Identitaet)
  db/
    schema.sql        SQL-Schema der Single-User-DB (eigene Datei, inkl. user_settings, session_settings und llm_models)
    crypto.py         Fernet-Ver-/Entschluesselung
    database.py       Low-Level-Persistenz: verschluesselte Single-User SQLite-Datei (einzige Stelle mit SQLite/Crypto)
  routers/            sessions.py, settings.py, models.py (LLM-Modell-Tiles), chat.py (serverseitige Generierung)
  services/chat.py    MessageService: Single Write Funnel — haelt pro heisser Session das volle In-Memory-Message-Memory,
                      SSE-Live-Stream an den Client (GET /api/chat/stream/{sid}), persistiert write-through ueber den Store
  services/store.py   UserStoreProtocol (Persistenz-Gateway): einziger DB-Zugriff fuer Router/Service
                      (SqliteUserStore = verschluesselte Single-User SQLite-Datei, kapselt asyncio.to_thread)
  services/memory_store.py  InMemoryUserStore (Test-Double)
  services/llm.py     LLM-Client (LlmClient: stream_completion mit Abort-Race, check_llm_connection)
  services/context.py LLM-Kontext aus der Session-DB via app.models.LlmContext
                      (inkl. Tool-Calls als assistant/tool-Messages)
  services/sse.py     SSE-Parsing/-Serialisierung (parse_sse_data, parse_sse_buffer, SseParser, sse_event); der LLM-Stream wird nicht gefiltert, alle Bloecke werden persistiert (Anzeige-Settings wirken clientseitig)
  services/ssrf.py    LlmUrlValidator / validate_llm_base_url (SSRF-Schutz fuer user-gesteuerte LLM-URLs)
  services/files.py   Upload-Verarbeitung (gestreamtes Lesen mit Byte-Cap, Kontingent, Expansion)
app/static/               Frontend (statisch, ohne Build-Schritt)
  index.html          schlanke Shell mit Partial-Platzhaltern
  partials/           eigene HTML-Dateien: side-panel, chat-window,
                      settings-overlay, model-overlay, session-settings-overlay,
                      edit-overlay (werden per js/html.js geladen)
  css/                base.css, components.css, bubbles.css (variables-gesteuertes
                      Bubble-Styling: Rolle + collapsed/expanded/selected),
                      responsive.css
  js/                 ES-Module: main, html, api, state, sessions, chat,
                      bubbles, attachments, settings, models, sessionSettings, theme, payload, util, icons
tests/
  test_*.py           Python-Unit-Tests (pytest + httpx TestClient)
  js/*.test.js        JS-Unit-Tests (node:test, ohne npm-Abhaengigkeiten)
  e2e/                Playwright-GUI-Tests der User Journey (+ Mock-LLM)
```

## Data storage

- Genau eine **verschluesselte SQLite-Datei** (`data/users/<uid>.db.enc`, Fernet) mit Sessions, Messages, der Tabelle **`user_settings`** (globale serverseitige Einstellungen inkl. `default_model_id`), der Tabelle **`session_settings`** (Einstellungen pro Session inkl. `model_id`) und der Tabelle **`llm_models`** (LLM-Modell-Tiles mit Verbindungsdaten; `api_key` ist ein Secret und wird nie per API ausgeliefert). Alte flache LLM-Keys (`base`/`host`/`port`/`model`/`api_key`) werden beim Oeffnen der DB einmalig in ein Tile migriert (`q_migrate_legacy_llm_settings`).
- uid und Verschluesselungsschluessel der DB werden aus dem **Server-Secret** abgeleitet (`single_user_identity` in `app/identity.py`) — es gibt keine lokale User-Tabelle und **keinen Login**: die App ist single-user.
- Das SQL-Schema der DB liegt in [`app/db/schema.sql`](../app/db/schema.sql); Low-Level-Zugriff (SQLite/Crypto) nur in [`app/db/database.py`](../app/db/database.py), alle Aufrufe darueber laufen ueber das Repository [`app/services/store.py`](../app/services/store.py).

## Configuration (.env)

Beim ersten Programmstart wird automatisch eine **`.env`** aus der gecheckten **`env-example`** erzeugt (die `.env` selbst ist gitignored; die Example-Datei heisst ohne fuehrenden Punkt, damit `.env*`-Ignore-Regeln sie nicht aus Versehen ausschliessen). Dort liegen alle globalen Variablen: Data-Root (`LEANCHAT_DATA_DIR`), Datenbankpfad (`LEANCHAT_USERS_DIR`), Server-Secret (`LEANCHAT_SECRET`), LLM-Endpunkt (`LEANCHAT_LLM_HOST`, `LEANCHAT_LLM_PORT`, `LEANCHAT_MODEL`, `LEANCHAT_API_KEY`), Host/Port (`LEANCHAT_HOST`, `LEANCHAT_PORT`). Alle Variablen werden in `app/config.py` (`AppConfig`) gelesen und liegen in der `.env`. Echte Systemumgebungsvariablen haben Vorrang vor der `.env`.

**Sicherheit/Limits** (ebenfalls in der `.env`, siehe `env-example`):

- **SSRF-Schutz**: pro User einstellbare LLM-URLs werden serverseitig validiert (`validate_llm_base_url`): nur `http/https` ohne Credentials; private/Loopback-/Link-Local-/reservierte Ziele (z. B. Cloud-Metadata `169.254.169.254`) werden blockiert, sobald der Server nicht auf Loopback bindet — ausser `LEANCHAT_ALLOW_PRIVATE_LLM=1`. Upstream-Fehlermeldungen enthalten nur den HTTP-Status, nie den Response-Body.
- **DoS-Limits**: Uploads werden gestreamt mit Byte-Cap gelesen (`LEANCHAT_MAX_UPLOAD_BYTES`, 413 bei Ueberschreitung), pro User gilt ein Attachment-Kontingent (`LEANCHAT_MAX_USER_STORAGE_BYTES`), und `/api/*`-Requests werden per Content-Length gedeckelt (`LEANCHAT_MAX_REQUEST_BYTES`, 413).
- **Header**: jede Response traegt CSP, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy` (Ausnahme: App-Seiten mit `?embed=1` erlauben Framing, siehe **Embed-Modus** in [features.md](features.md)); bei TLS (`LEANCHAT_SSL_CERTFILE`) zusaetzlich HSTS.
- **Page-Visit-Stack**: der Server fuehrt einen Stack besuchter Seiten (`LEANCHAT_VISIT_STACK_SIZE`, Default 20). Da die App eine SPA ist, bekommt jede In-App-View (Session) einen eigenen URL-Pfad (`/s/<id>`, serverseitig als SPA-Route bedient): Der Client setzt ihn per History-API (`pushState`/`popstate`) und meldet ihn zusaetzlich an `POST /api/visits` — die Zurueck-Taste wechselt so auch innerhalb der App die zuletzt besuchte Session, und die Session-ID steht sichtbar in der Browser-URL.

## Tests

```bash
python -m pytest                  # Python-Unit-Tests (API, DB, Krypto, Chat-Proxy, Security)
npm test                          # JS-Unit-Tests (node:test)
python -m ruff check app tests    # Lint (CI-Job `lint`)
python -m mypy                    # Typecheck, strict (CI-Job `typecheck`)
python -m pytest -m e2e tests/e2e # GUI-Tests mit Playwright (braucht `playwright install chromium`)
```

### User-Journey-GUI-Test manuell gegen ein echtes LLM

Der e2e-Test laeuft standardmaessig gegen den lokalen Mock-LLM. Der gleiche Test
laesst sich manuell eins zu eins gegen ein echtes OpenAI-kompatibles LLM
ausfuehren (Opt-in, nie automatisch):

```bash
export LEANCHAT_E2E_REAL_LLM=1
export LEANCHAT_E2E_LLM_BASE="https://api.openai.com/v1"
export LEANCHAT_E2E_API_KEY="sk-..."
python -m pytest -m e2e tests/e2e
```

Details siehe [e2e_real_llm.md](e2e_real_llm.md).

## Tech

- Backend: FastAPI + uvicorn, httpx (SSE-Client zum LLM), cryptography (Fernet), argon2-cffi (Schluesselableitung), SQLite (stdlib)
- Frontend: statische HTML/CSS + vanilla JS als ES-Module, kein Build-Tool
- OpenAI-compatible protocol: `POST {baseURL}/chat/completions`, `Authorization: Bearer {key}`, `stream: true`
- Supports `delta.content`, `delta.reasoning_content` and `delta.tool_calls`
