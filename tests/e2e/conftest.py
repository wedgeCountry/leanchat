from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_DIR = Path(__file__).resolve().parent
E2E_SECRET = "e2e-secret"

# Init script that stubs speechSynthesis/SpeechSynthesisUtterance (system TTS without real
# audio in headless Chromium); counters live on window.__tts. speechSynthesis is a
# getter-only property on window -> override via defineProperty (assignment is a no-op).
SPEECH_STUB = """
window.__tts = { speakCalls: 0, cancelCalls: 0 };
Object.defineProperty(window, "speechSynthesis", {
  configurable: true,
  value: {
    speak() { window.__tts.speakCalls++; },
    cancel() { window.__tts.cancelCalls++; },
    getVoices() { return []; },
  },
});
window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for_port(port: int, timeout: float = 15.0) -> None:
    import urllib.error
    import urllib.request

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            return
        except urllib.error.HTTPError:
            return  # server responds (e.g. 404 from the mock LLM) -> reachable
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"Server auf Port {port} nicht erreichbar")


def real_llm_requested() -> bool:
    """Manual run against a real LLM (opt-in, never automatic)."""
    return os.environ.get("LEANCHAT_E2E_REAL_LLM", "").lower() in ("1", "true", "yes")


@pytest.fixture(scope="session")
def mock_llm_port():
    if real_llm_requested():
        yield None  # no mock: LEANCHAT_E2E_LLM_BASE comes from the environment
        return
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "mock_llm:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=E2E_DIR,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port(port)
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture(scope="session")
def llm_expect(mock_llm_port):
    """Expected LLM responses depending on mode (mock vs. real LLM)."""
    if mock_llm_port is None:
        return {
            "default": None,  # real LLM: any non-empty response
            "file": "Krokodil-Ledertasche",  # file content must appear in the response
            "lorem": None,  # Lorem ipsum file: any non-empty response
            "timeout_ms": 120000,
        }
    return {"default": "Hallo Welt", "file": "Krokodil-Ledertasche", "lorem": "Lorem ipsum", "timeout_ms": 30000}


@pytest.fixture(scope="session")
def server_port(mock_llm_port, tmp_path_factory):
    # e2e tests check persistence exclusively via the public API
    # (GET /API/sessions/{id}); the server's data directory stays hidden from the tests.
    data_dir = tmp_path_factory.mktemp("leanchat-e2e-data")
    port = _free_port()
    if mock_llm_port is not None:
        llm_base = f"http://127.0.0.1:{mock_llm_port}/v1"
        api_key = "e2e-api-key"
    else:
        # Dedicated variables so the run never accidentally inherits them from the .env
        # explicit opt-in for the manual real-LLM run.
        llm_base = os.environ.get("LEANCHAT_E2E_LLM_BASE", "")
        api_key = os.environ.get("LEANCHAT_E2E_API_KEY", "")
        if not llm_base:
            pytest.skip("LEANCHAT_E2E_REAL_LLM=1 gesetzt, aber LEANCHAT_E2E_LLM_BASE fehlt in der Umgebung")
    parsed = urlparse(llm_base if "://" in llm_base else "http://" + llm_base)
    env = dict(
        os.environ,
        LEANCHAT_DATA_DIR=str(data_dir),
        LEANCHAT_SECRET=E2E_SECRET,
        LEANCHAT_API_KEY=api_key,
        LEANCHAT_LLM_HOST=parsed.hostname or "127.0.0.1",
        LEANCHAT_LLM_PORT=str(parsed.port or ""),
        # Pin the loopback host so that a local .env (e.g. LEANCHAT_HOST=0.0.0.0)
        # does not disable the SSRF protection and block the mock LLM (127.0.0.1)
        LEANCHAT_HOST="127.0.0.1",
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port(port)
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture()
def page(server_port):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context()
        pg = context.new_page()
        yield pg
        context.close()
        browser.close()


@pytest.fixture()
def base_url(server_port):
    return f"http://127.0.0.1:{server_port}"
