"""Admission: only as many API requests are handled at once as the app can
serve without one waiting on another.

A handler needs a worker thread and a database connection, in turns: a request
keeps its connection while it queues for a thread (between its dependencies and
its handler, and again to close the session), and a handler keeps its thread
while it waits for a connection. With more requests inside than there are
threads and connections, the two queues feed each other: at 100 concurrent
downloads every request spent most of its time waiting for whatever another
waiting request held, the pool timed out for most of them, and throughput fell
from ~26 downloads a second (at 25 visitors) to about one (promotion analysis
F-028, re-measured 2026-12-28 after the second connection per request was gone).

So the wait is moved to the door, where a waiting request holds NOTHING: at most
`limit` requests are inside (`database.request_thread_limit`, below both the
thread and the connection count), the rest queue here for up to `max_wait_sec`
and are then answered `503 SERVER_BUSY` with `Retry-After`.

The slot is given back when the response STARTS, not when it ends: a download
or an SSE stream can last hours and must not occupy the door for that time; what
needs threads and connections - the dependencies and the handler - is done by
then. Pure ASGI, zero I/O.
"""

from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger("fileheron.admission")

# Answered without waiting for a slot: the health check must be able to say
# "alive" exactly when the app is at its limit.
_NEVER_QUEUED = ("/api/health",)


class AdmissionMiddleware:
    def __init__(self, app, *, limit: int, max_wait_sec: float) -> None:
        self.app = app
        self.limit = limit
        self.max_wait_sec = max_wait_sec
        self._slots: asyncio.Semaphore | None = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not path.startswith("/api/") or path in _NEVER_QUEUED:
            await self.app(scope, receive, send)
            return
        if self._slots is None:
            self._slots = asyncio.Semaphore(self.limit)
        slots = self._slots
        try:
            await asyncio.wait_for(slots.acquire(), timeout=self.max_wait_sec)
        except TimeoutError:
            await self._busy(scope, send)
            return

        held = True

        def give_back() -> None:
            nonlocal held
            if held:
                held = False
                slots.release()

        async def send_and_release(message) -> None:
            if message["type"] == "http.response.start":
                give_back()
            await send(message)

        try:
            await self.app(scope, receive, send_and_release)
        finally:
            give_back()

    async def _busy(self, scope, send) -> None:
        state = scope.get("state") or {}
        request_id = state.get("request_id")
        logger.warning("at the limit for %.0f s: answered 503 SERVER_BUSY", self.max_wait_sec)
        body: dict = {"error": "The server is busy. Please try again in a moment.", "code": "SERVER_BUSY"}
        if request_id:
            body["request_id"] = request_id
        payload = json.dumps(body).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                    (b"retry-after", b"2"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})
