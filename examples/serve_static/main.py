"""Example consumer app: serve the static frontend shipped inside the wheel, behind a login.

Build the wheel in the repo root (python -m build), create a venv, install the
wheel plus the requirements next to this file, then run from this directory:

    uvicorn main:app --host 127.0.0.1 --port 8000

Credentials come from EXAMPLE_USER / EXAMPLE_PASSWORD (default admin/admin;
override via env vars - this is a demo, run it on loopback only).
"""

import os
from collections.abc import Awaitable, Callable
from importlib.resources import as_file, files

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, URLSafeSerializer

USER = os.environ.get("EXAMPLE_USER", "admin")
PASSWORD = os.environ.get("EXAMPLE_PASSWORD", "admin")
serializer = URLSafeSerializer(os.environ.get("EXAMPLE_SECRET", "dev-only-secret"))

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


with as_file(files("app") / "static") as static_path:
    app.mount("/", StaticFiles(directory=static_path, html=True), name="static")
