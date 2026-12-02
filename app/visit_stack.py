import hashlib
from collections import deque
from typing import Optional

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Single-User-App (kein Login): ein fester Stack-Schluessel genuegt
SINGLE_USER_STACK_KEY = hashlib.sha256(b"leanchat-single-user").hexdigest()
FALLBACK_TARGET = "/"


class VisitStackStore:
    """Page-visit stacks (ein Stack beim Single-User-Modus).

    Top of a stack is the last visited page. Bounded by ``max_size``: when full,
    the oldest entry is dropped. In-memory only - a server restart empties all
    stacks.
    """

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._stacks: dict[str, deque[str]] = {}

    def push(self, key: str, path: str) -> None:
        stack = self._stacks.setdefault(key, deque(maxlen=self._max_size))
        if not stack or stack[-1] != path:
            stack.append(path)

    def top(self, key: str) -> Optional[str]:
        stack = self._stacks.get(key)
        return stack[-1] if stack else None

    def drop(self, key: str) -> None:
        self._stacks.pop(key, None)

    def __len__(self) -> int:
        return len(self._stacks)


def _wants_html(request: Request) -> bool:
    """A browser navigation (not fetch()/XHR)."""
    return (
        request.method in ("GET", "HEAD")
        and "text/html" in request.headers.get("accept", "")
        and "x-requested-with" not in request.headers
    )


class VisitStackMiddleware:
    """Pure ASGI middleware (also sees WebSockets, passes them through untouched).

    Records visited pages (GET, HTML response) on the single user's stack.
    Non-navigation requests pass through unchanged.
    """

    def __init__(
        self,
        app: ASGIApp,
        non_page_prefixes: tuple[str, ...] = ("/api", "/static"),
        record_fetches: bool = False,
    ) -> None:
        self.app = app
        self.non_page_prefixes = non_page_prefixes
        self.record_fetches = record_fetches

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        is_page = not path.startswith(self.non_page_prefixes) and "." not in path.rsplit("/", 1)[-1]
        if not is_page:
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        if not (_wants_html(request) or self.record_fetches):
            await self.app(scope, receive, send)
            return
        store: VisitStackStore = scope["app"].state.visit_stacks
        query = scope.get("query_string", b"").decode("ascii")
        visited = path + (f"?{query}" if query else "")
        status = 0
        content_type = ""

        async def send_wrapper(message: Message) -> None:
            nonlocal status, content_type
            if message["type"] == "http.response.start":
                status = message["status"]
                for name, value in message["headers"]:
                    if name == b"content-type":
                        content_type = value.decode("latin-1")
            await send(message)

        await self.app(scope, receive, send_wrapper)
        if status == 200 and content_type.startswith("text/html"):
            store.push(SINGLE_USER_STACK_KEY, visited)
