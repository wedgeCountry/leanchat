# Example: embed the LeanChat chat panel in a consumer app

Consumer app that installs the `leanchat` wheel and adds a floating "KI"
button (bottom right) to its own page. Clicking it opens the LeanChat chat
panel — served from the wheel — in an overlay iframe (`/s/?embed=1`, the app's
embed mode). The wheel's own FastAPI app (`app.main:app`) is mounted at `/` as
the fallback, so `/api/*`, `/s/*` and the static assets (`/css/*`, `/js/*`,
`/partials/*`) all come from the installed wheel. Loopback only — the app has
no authentication.

The example is self-contained: on first start it creates its own `.env` from
`env-example` in this directory and keeps its own database in `./data`
(override with `LEANCHAT_DATA_DIR`) — nothing is written to the repo root or
into site-packages. It also sets the display settings `show_reasoning` and
`show_tool_output` to off in its own database, so the embedded chat panel
renders neither reasoning nor tool bubbles (display-only settings — the data is
still persisted and reappears when switched back on). In embed mode
(`?embed=1`) the session settings gear is hidden as well.

## Run

```bash
# in the repo root: build the wheel
python -m build

# in this directory: fresh venv, install wheel + requirements
python -m venv .venv
. .venv/bin/activate
pip install ../../dist/leanchat-0.2.0-py3-none-any.whl -r requirements.txt

# LLM endpoint (OpenAI-compatible): edit the .env that is created on first
# start (LEANCHAT_LLM_HOST / LEANCHAT_LLM_PORT / LEANCHAT_API_KEY / LEANCHAT_MODEL)
uvicorn main:app --host 127.0.0.1 --port 8000
```

Then open http://127.0.0.1:8000/ and click the "KI" button bottom right — the
chat panel from the wheel opens in the overlay.

## Endpoints

- `GET /` — the example page (KI button + overlay)
- `GET /example.js`, `GET /example.css` — button/overlay assets of the example
- `GET /healthz` — plain health check (`{"ok": true}`)
- everything else (`/s/*`, `/api/*`, `/css/*`, `/js/*`, `/partials/*`) — the
  LeanChat app from the installed wheel, mounted at `/`
