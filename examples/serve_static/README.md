# Example: static frontend from the installed wheel, behind a login

Shows the consumer side of the packaging pattern: the `leanchat` wheel ships
its static frontend as package data inside the `app` package, so any app that
installs the wheel can serve it via `StaticFiles` — here behind a minimal
login gate. On top of the served UI, a floating KI-Chat button (bottom right)
opens an overlay chat that asks an OpenAI-compatible LLM.

## Run

```bash
# in the repo root: build the wheel
python -m build

# in this directory: fresh venv, install wheel + requirements
python -m venv .venv
. .venv/bin/activate
pip install ../../dist/leanchat-0.2.0-py3-none-any.whl -r requirements.txt

# demo credentials default to admin/admin; override via env (loopback only!)
export EXAMPLE_USER=admin EXAMPLE_PASSWORD=change-me EXAMPLE_SECRET=change-me
# LLM for the KI-Chat overlay (OpenAI-compatible endpoint)
export EXAMPLE_LLM_BASE_URL=http://127.0.0.1:8000/v1
export EXAMPLE_LLM_API_KEY=...        # optional
export EXAMPLE_LLM_MODEL=gpt-4o-mini
uvicorn main:app --host 127.0.0.1 --port 8000
```

Then open http://127.0.0.1:8000/ — you are redirected to `/login`, and after
signing in the app serves `app/static/index.html` (and `/js/*`, `/css/*`,
`/partials/*`) from the installed wheel via `importlib.resources.files("app")`.
The page gets `/example-widget.js` + `/example-widget.css` injected before
`</body>`: a floating "KI" button bottom right opens the overlay chat, which
POSTs to `/api/example-chat` on this example app (proxied to the configured
LLM). `GET /healthz` stays unauthenticated.
