# LeanChat

A lean chat for OpenAI-compatible LLM endpoints — with a FastAPI backend and encrypted SQLite storage. Single-user, no login.

A minimalist alternative to OpenWebUI: only the features you really need, an elegant light/dark theme, and nothing else.

## Features

- **Sessions** with live streaming, abort, and edit & resend
- **Multiple LLM models** — configure endpoints once, pick per session, test the connection
- **Attachments & speech** — file upload, camera, voice input and read-aloud
- **Per-session settings** — override system prompt and model individually
- **Light/dark theme**, mobile-friendly, embeddable via `?embed=1`
- **Encrypted at rest** — one encrypted database file, no login needed

## Quick Start

```bash
pip install -e ".[dev]"
python -m app    # automatically creates a .env from env-example on first start
```

Then open `http://127.0.0.1:8000` in the browser, adjust `.env` (e.g. `LEANCHAT_API_KEY`) and start chatting — no login needed.

## Configuration

All settings live in the **`.env`** (created from [`env-example`](env-example) on first start; real environment variables take precedence):

- `LEANCHAT_LLM_HOST` / `LEANCHAT_LLM_PORT` / `LEANCHAT_MODEL` / `LEANCHAT_API_KEY` — your LLM endpoint
- `LEANCHAT_DATA_DIR` / `LEANCHAT_SECRET` / `LEANCHAT_HOST` / `LEANCHAT_PORT` — server & storage

All options including upload and request limits are documented in [`env-example`](env-example).

> **Note:** There is no login — anyone who can reach the server can use the app. Run it on loopback or in trusted networks only.

## Documentation

- [SPEC.md](SPEC.md) — functional specification
- [docs/features.md](docs/features.md) — detailed feature documentation
- [docs/architecture.md](docs/architecture.md) — architecture, storage layout, security details
- [docs/](docs/) — e2e tests (also against a real LLM)
- [AGENTS.md](AGENTS.md) — development, tests & contributor guidelines

## License

MIT
