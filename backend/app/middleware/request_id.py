"""RequestIdMiddleware: ensures every request has a request_id available on
`request.state.request_id` and echoed back in the X-Request-Id response header.

The id is always minted here, never taken from the request (an inbound
X-Request-Id is only echoed back, as X-Client-Request-Id): 32 random hex digits,
the shape of nginx's $request_id, which the probe limiter's shed
(docker/frontend/nginx.conf `@probe_shed`) puts in its body. A uuid4's fixed
version and variant digits told a scanner which of the two had answered. Same
width as before, so the String(64) columns it is stored in are unaffected.

Implemented as **pure ASGI** (not Starlette's BaseHTTPMiddleware): the latter
pipes the response through an anyio stream wrapper, which defeats
``FileResponse``'s zero-copy ``os.sendfile`` and throttles large downloads to a
crawl. A pure-ASGI middleware only wraps ``send`` to inject the header on the
response-start message and leaves the body path (incl. sendfile) untouched.
"""

from __future__ import annotations

import secrets

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HEADER = "X-Request-Id"
_HEADER_LOWER = b"x-request-id"


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        incoming: str | None = None
        for key, value in scope.get("headers", []):
            if key == _HEADER_LOWER:
                incoming = value.decode("latin-1")
                break
        # ALWAYS ours. An inbound X-Request-Id used to become the value
        # persisted in audit_log and error_log, so a caller could pick the
        # correlation key their own rows are filed under: an incident responder
        # filtering on it got an arbitrary set of unrelated events, and distinct
        # requests could be collapsed into one (audit #2). A client value is
        # still echoed back for its own tracing, under a separate header, but it
        # is not what anything is stored against.
        request_id = secrets.token_hex(16)
        client_id = incoming if incoming and len(incoming) <= 64 else None
        # Backed by scope["state"], so request.state.request_id resolves
        # downstream (routers, audit service, error handlers).
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message.setdefault("headers", []))
                headers[_HEADER] = request_id
                if client_id is not None:
                    headers["X-Client-Request-Id"] = client_id
            await send(message)

        await self._app(scope, receive, send_wrapper)
