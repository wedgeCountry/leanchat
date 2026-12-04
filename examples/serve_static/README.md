# Example: static frontend from the installed wheel, behind a login

Shows the consumer side of the packaging pattern: the `leanchat` wheel ships
its static frontend as package data inside the `app` package, so any app that
installs the wheel can serve it via `StaticFiles` — here behind a minimal
login gate.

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
uvicorn main:app --host 127.0.0.1 --port 8000
```

Then open http://127.0.0.1:8000/ — you are redirected to `/login`, and after
signing in the app serves `app/static/index.html` (and `/js/*`, `/css/*`,
`/partials/*`) from the installed wheel via `importlib.resources.files("app")`.
`GET /healthz` stays unauthenticated.
