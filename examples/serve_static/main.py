"""Example consumer app: serve the static frontend shipped inside the wheel, behind a login.

Build the wheel in the repo root (python -m build), create a venv, install the
wheel plus the requirements next to this file, then run from this directory:

    uvicorn main:app --host 127.0.0.1 --port 8000

Credentials come from EXAMPLE_USER / EXAMPLE_PASSWORD (default admin/admin;
override via env vars - this is a demo, run it on loopback only).

The KI-Chat overlay button talks to an OpenAI-compatible LLM configured via
EXAMPLE_LLM_BASE_URL / EXAMPLE_LLM_API_KEY / EXAMPLE_LLM_MODEL.
"""

import os
from collections.abc import Awaitable, Callable
from importlib.resources import as_file, files
from pathlib import Path

import httpx
from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeSerializer
from pydantic import BaseModel

USER = os.environ.get("EXAMPLE_USER", "admin")
PASSWORD = os.environ.get("EXAMPLE_PASSWORD", "admin")
serializer = URLSafeSerializer(os.environ.get("EXAMPLE_SECRET", "dev-only-secret"))

LLM_BASE_URL = os.environ.get("EXAMPLE_LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.environ.get("EXAMPLE_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("EXAMPLE_LLM_MODEL", "gpt-4o-mini")

HERE = Path(__file__).resolve().parent

app = FastAPI(title="leanchat static-from-wheel example")

LOGIN_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Login</title></head>
<body>
<h1>Login</h1>
{error}
<form method="post" action="/login">
  <label>User <input name="username" autocomplete="username" /></label>
  <label>Password <input name="password" type="password" autocomplete="current-password" /></label>
  <button type="submit">Sign in</button>
</form>
</body>
</html>"""

WIDGET_INJECT = (
    '<link rel="stylesheet" href="/example-widget.css" />\n'
    '<script type="module" src="/example-widget.js"></script>\n'
)


@app.middleware("http")
async def require_login(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.url.path in ("/login", "/healthz"):
        return await call_next(request)
    try:
        session = serializer.loads(request.cookies.get("session", ""))
    except BadSignature:
        session = None
    if not session or session.get("user") != USER:
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


@app.get("/login", include_in_schema=False)
def login_page() -> HTMLResponse:
    return HTMLResponse(LOGIN_PAGE.format(error=""))


@app.post("/login", include_in_schema=False)
def login(username: str = Form(), password: str = Form()) -> Response:
    if username != USER or password != PASSWORD:
        return HTMLResponse(LOGIN_PAGE.format(error="<p>Invalid credentials</p>"), status_code=401)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie("session", serializer.dumps({"user": USER}), httponly=True)
    return response


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, bool]:
    return {"ok": True}


def _render_index() -> HTMLResponse:
    index = (files("app") / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(index.replace("</body>", WIDGET_INJECT + "</body>"))


@app.get("/", include_in_schema=False)
def root() -> HTMLResponse:
    return _render_index()


@app.get("/s/{sid:path}", include_in_schema=False)
def session_page(sid: str) -> HTMLResponse:
    return _render_index()


@app.get("/example-widget.js", include_in_schema=False)
def widget_js() -> FileResponse:
    return FileResponse(HERE / "widget.js")


@app.get("/example-widget.css", include_in_schema=False)
def widget_css() -> FileResponse:
    return FileResponse(HERE / "widget.css")


class ChatIn(BaseModel):
    message: str
    history: list[dict[str, str]] = []


@app.post("/api/example-chat", include_in_schema=False)
async def example_chat(payload: ChatIn) -> JSONResponse:
    if not LLM_BASE_URL:
        return JSONResponse({"detail": "LLM nicht konfiguriert: EXAMPLE_LLM_BASE_URL fehlt"}, status_code=503)
    messages = payload.history + [{"role": "user", "content": payload.message}]
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            upstream = await client.post(
                f"{LLM_BASE_URL}/chat/completions",
                json={"model": LLM_MODEL, "messages": messages, "stream": False},
                headers=headers,
            )
        upstream.raise_for_status()
        reply = upstream.json()["choices"][0]["message"]["content"]
    except Exception:
        return JSONResponse({"detail": "LLM-Upstream-Fehler"}, status_code=502)
    return JSONResponse({"reply": reply})


with as_file(files("app") / "static") as static_path:
    app.mount("/", StaticFiles(directory=static_path, html=True), name="static")
