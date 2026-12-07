"""Refuse a request body over its route's cap with 413 PAYLOAD_TOO_LARGE.

FastAPI reads and parses a body BEFORE any dependency or handler code runs -
authentication, the rate limiters, the opt-in gates - so every route that
declares a body model held whatever an anonymous caller sent in memory (twice:
Starlette joins the chunks) and ran `json.loads` on it on the event loop. The
only cap was nginx's 64k on `/api/telemetry/`, and the documented Traefik
routing sends `/api` straight to the backend, past nginx: two concurrent 400 MB
posts would OOM-kill the 1 GB backend (audit 2026-12-06, B5-01). This cap is in
the process, so every topology passes it.

Pure ASGI, like its neighbours. It counts what the app actually reads: a
declared Content-Length over the cap is refused at the first read, before a
byte is pulled; a chunked body when the running total crosses it. Either way the
read raises a 413 HTTPException, which FastAPI's body parsing re-raises and the
exception handlers turn into the usual envelope. A route that never reads its
body is not refused - it buffers nothing.
"""

from __future__ import annotations

from collections.abc import Mapping

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_TOO_LARGE = "Request body too large."


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp, *, default: int, caps: Mapping[str, int]) -> None:
        self._app = app
        self._default = default
        # Longest prefix first, so a narrower entry wins over a broader one.
        self._caps = sorted(caps.items(), key=lambda item: len(item[0]), reverse=True)

    def cap_for(self, path: str) -> int:
        return next((cap for prefix, cap in self._caps if path.startswith(prefix)), self._default)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        cap = self.cap_for(scope["path"])
        declared = Headers(scope=scope).get("content-length", "")
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            if declared.isdigit() and int(declared) > cap:
                raise HTTPException(413, _TOO_LARGE)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > cap:
                    raise HTTPException(413, _TOO_LARGE)
            return message

        await self._app(scope, limited_receive, send)
