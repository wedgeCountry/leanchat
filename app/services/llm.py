"""HTTP client for the OpenAI-compatible LLM endpoint (chat completions as SSE stream).

``LlmClient`` encapsulates base_url/api_key/timeout; ``stream_completion`` and
``check_llm_connection`` are thin module-level wrappers for the callers
(MessageService, settings test). Abort is raced via ``race_abort`` against opening
the response and every chunk read.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Awaitable, Callable, TypeVar

import httpx

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)

ClientFactory = Callable[..., httpx.AsyncClient]

T = TypeVar("T")


def filter_request_messages(messages: list[dict[str, Any]], show_system_prompt: bool) -> list[dict[str, Any]]:
    """Server-side filtering of the request: only include the system prompt when enabled."""
    if show_system_prompt:
        return messages
    return [m for m in messages if m.get("role") != "system"]


async def race_abort(awaitable: Awaitable[T], abort: asyncio.Event | None) -> tuple[T | None, bool]:
    """Await ``awaitable`` unless ``abort`` fires first -> ``(result, aborted)``.

    On abort the hanging awaitable is cancelled.
    """
    if abort is None:
        return await awaitable, False
    task = asyncio.ensure_future(awaitable)
    abort_wait = asyncio.ensure_future(abort.wait())
    try:
        done, _pending = await asyncio.wait({task, abort_wait}, return_when=asyncio.FIRST_COMPLETED)
        if abort_wait in done:
            task.cancel()
            return None, True
        return task.result(), False
    finally:
        for t in (task, abort_wait):
            if not t.done():
                t.cancel()
        await asyncio.gather(task, abort_wait, return_exceptions=True)


async def aiter_until_abort(chunks: AsyncIterator[bytes], abort: asyncio.Event | None) -> AsyncIterator[bytes]:
    """Yields chunks like ``chunks``, but ends immediately once ``abort`` is set.

    The hung read is cancelled: an abort thus also works when the LLM (still)
    delivers no further chunks.
    """
    if abort is None:
        async for chunk in chunks:
            yield chunk
        return
    it = chunks.__aiter__()
    while not abort.is_set():
        try:
            nxt, aborted = await race_abort(it.__anext__(), abort)
        except StopAsyncIteration:
            return
        if aborted or nxt is None:
            return
        yield nxt


class LlmClient:
    """Client for an OpenAI-compatible endpoint (base_url + api_key)."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._client_factory = client_factory or httpx.AsyncClient

    @property
    def chat_completions_url(self) -> str:
        return self._base_url + "/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def check_connection(self, model: str = "") -> tuple[bool, str, list[str]]:
        """Checks reachability, API key and (if ``model`` is set) model availability via
        GET {base}/models. Returns: (ok, detail, offered) - ``offered`` is the list of
        model IDs from /models (empty if not evaluable). The detail messages are
        self-describing and distinguish: unreachable / 401 / 403 / HTTP x / model not offered."""
        url = self._base_url + "/models"
        try:
            async with self._client_factory(timeout=5.0) as client:
                res = await client.get(url, headers=self._headers())
        except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError):
            return False, f"LLM-Server nicht erreichbar ({url})", []
        if res.status_code == 401:
            return False, f"HTTP 401 von {url} – API-Schlüssel ungültig oder fehlt", []
        if res.status_code == 403:
            return False, f"HTTP 403 von {url} – Zugriff verweigert (API-Schlüssel prüfen)", []
        if res.status_code >= 400:
            return False, f"{url} -> HTTP {res.status_code}", []
        try:
            offered = [str(m.get("id")) for m in res.json().get("data", []) if isinstance(m, dict) and m.get("id")]
        except ValueError:
            offered = []
        if model and offered:
            if model not in offered:
                shown = ", ".join(offered[:5]) + (" …" if len(offered) > 5 else "")
                return False, f"Modell „{model}“ nicht verfügbar auf {url} (angeboten: {shown})", offered
            return True, f"Modell „{model}“ verfügbar", offered
        # empty model or non-evaluable list: reachability ok, model not checkable
        return True, f"{url} -> HTTP {res.status_code}", offered

    async def stream_completion(
        self,
        payload: dict[str, Any],
        settings: dict[str, bool] | None = None,
        abort: asyncio.Event | None = None,
    ) -> AsyncIterator[str]:
        """Forwards a chat-completions request as an SSE stream.

        ``settings`` only filters the request (``show_system_prompt``). The response stream
        is never filtered: display settings (``show_reasoning``/``show_tool_output``)
        act client-side (visibility.js) and must not thin out the stream, otherwise
        tool results/reasoning would not land in the DB and would be missing when shown again.
        ``abort`` is raced against opening the response and every chunk read;
        on abort the upstream connection is closed immediately.
        """
        flags = settings or {}
        payload = {
            **payload,
            "messages": filter_request_messages(payload.get("messages", []), flags.get("show_system_prompt", True)),
        }
        async with self._client_factory(timeout=self._timeout) as client:
            # Reachability of the LLM server follows from the POST itself:
            # ConnectError/TimeoutError propagate and are persisted by the caller
            # (MessageService) as a system message.
            stream_cm = client.stream("POST", self.chat_completions_url, headers=self._headers(), json=payload)
            res, aborted = await race_abort(stream_cm.__aenter__(), abort)
            if aborted or res is None:
                return
            try:
                if res.status_code >= 400:
                    # Read the upstream body, but never pass it to the client (info leak on internal targets)
                    await res.aread()
                    detail = f"HTTP {res.status_code}"
                    if res.status_code == 422:
                        detail += " (Anfrage vom LLM-Server abgelehnt – evtl. zu großer Kontext; alte Nachrichten per Kontext-Checkbox abwählen)"
                    yield f"data: {json.dumps({'error': detail})}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                raw = aiter_until_abort(res.aiter_bytes(), abort)
                async for chunk in raw:
                    yield chunk.decode("utf-8", errors="replace")
            finally:
                await stream_cm.__aexit__(None, None, None)


async def stream_completion(
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    settings: dict[str, bool] | None = None,
    client_factory: ClientFactory | None = None,
    abort: asyncio.Event | None = None,
    read_timeout_s: float | None = None,
) -> AsyncIterator[str]:
    """Module-level wrapper around ``LlmClient.stream_completion`` (entry point for MessageService).

    ``read_timeout_s`` bounds the time without bytes from the upstream (read=None = unlimited,
    previous behavior): a hanging upstream read then raises httpx.ReadTimeout
    instead of blocking the generation forever.
    """
    timeout = DEFAULT_TIMEOUT
    if read_timeout_s:
        timeout = httpx.Timeout(connect=10.0, read=read_timeout_s, write=30.0, pool=10.0)
    client = LlmClient(base_url, api_key, timeout=timeout, client_factory=client_factory)
    async for chunk in client.stream_completion(payload, settings=settings, abort=abort):
        yield chunk


async def check_llm_connection(base_url: str, api_key: str, model: str = "") -> tuple[bool, str, list[str]]:
    return await LlmClient(base_url, api_key).check_connection(model)
