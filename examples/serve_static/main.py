"""Example consumer app: embed the LeanChat chat panel from the installed wheel.

Build the wheel in the repo root (python -m build), create a venv, install the
wheel plus the requirements next to this file, then run from this directory:

    uvicorn main:app --host 127.0.0.1 --port 8000

The example page at / has a floating "KI" button that opens the LeanChat chat
panel in an overlay iframe (/s/?embed=1, the app's embed mode). The wheel's
own FastAPI app (app.main:app) is mounted at / as fallback, so /api/*, /s/*
and the static assets all come from the wheel.

The example is self-contained: on first start it creates its own .env from
env-example next to this file and uses its own database in ./data (override
with LEANCHAT_DATA_DIR) - nothing is written to the repo root or site-packages.
Run it on loopback only; the app has no authentication.
"""

import asyncio
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.config import ensure_env_file, load_env_file

HERE = Path(__file__).resolve().parent

# Eigenes .env und eigene Datenbank: muss vor dem Import von app.main stehen,
# das beim Import bootstrap_env()/load_config() ausfuehrt.
os.environ.setdefault("LEANCHAT_DATA_DIR", str(HERE / "data"))
ensure_env_file(HERE / ".env", HERE / "env-example")
load_env_file(HERE / ".env")

from app.main import app as leanchat_app  # noqa: E402
from app.services.settings import to_db  # noqa: E402


async def _preset_display_settings() -> None:
    # Anzeige-Settings des Beispiels auf "aus": Reasoning- und Tool-Bubbles rendert
    # das eingebettete Chat-Panel nicht (visibility.js); in die DB landen sie trotzdem.
    # Nur fehlende Keys setzen - eine eigene Wahl bleibt erhalten.
    store = leanchat_app.state.store
    current = await store.get_user_settings(leanchat_app.state.user)
    missing = {key: to_db(False) for key in ("show_reasoning", "show_tool_output") if key not in current}
    if missing:
        await store.update_user_settings(leanchat_app.state.user, missing)


asyncio.run(_preset_display_settings())

app = FastAPI(title="leanchat embed example")


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.get("/", include_in_schema=False)
def root() -> FileResponse:
    return FileResponse(HERE / "index.html")


@app.get("/example.js", include_in_schema=False)
def example_js() -> FileResponse:
    return FileResponse(HERE / "example.js")


@app.get("/example.css", include_in_schema=False)
def example_css() -> FileResponse:
    return FileResponse(HERE / "example.css")


app.mount("/", leanchat_app, name="leanchat")
