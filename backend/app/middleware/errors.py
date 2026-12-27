"""Error envelope:

    { "error": "Human readable message",
      "code":  "MACHINE_CODE",
      "details": { ... optional ... } }

All 4xx/5xx responses produced by the app conform to this shape so the
frontend never has to switch on error formats.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..utils.client_ip import get_client_ip

logger = logging.getLogger("fileheron.errors")

# Friendly codes for framework-raised HTTPExceptions (route-not-found 404, 405,
# …). App code uses AppError with its own codes; this only covers the exceptions
# Starlette/FastAPI raise themselves.
_HTTP_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "AUTH_REQUIRED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    406: "NOT_ACCEPTABLE",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    429: "RATE_LIMITED",
}

# Known-benign error codes that are never worth capturing in the error log.
# JOB_NOT_FOUND: the self-update UI polls GET /api/admin/system/update-jobs/{id}
# every couple of seconds while the executor is rewriting the job record. The
# record is NOT wiped by the container swap - it lives on the data/updater bind
# mount that backend, shim and executor all share - so a 404 here means the poll
# read the file between a writer's truncate and its write, or a newer job replaced
# it. Expected noise from a poll racing a writer, not an error and not an attack.
# If these ever need chasing, the signal is the backend log's "state file
# unreadable" tracebacks (services/release_apply.py::_read_state), not this table.
#
# TOKEN_EXPIRED: the 15-minute access token reaching its exp. The SPA refreshes
# REACTIVELY - there is no proactive refresh timer, so a 401 is how expiry is
# discovered - and the notification bell's SSE loop re-mints a stream token every
# ~61.5s (60s server close + 1500ms backoff), which makes it the only timer-driven
# authenticated request in the product and therefore ALWAYS the one that trips the
# boundary first. So this is emitted exactly once per token lifetime per open tab,
# forever, and is always followed within the same second by a successful
# /api/auth/refresh and a successful replay. It is a protocol step, not an error.
# Suppressed by CODE, not by status: AUTH_REQUIRED, INVALID_CREDENTIALS, a
# second-factor completion sent without a code (TOTP_REQUIRED from /2fa/complete)
# and the scanner-bait 401s are all still captured - the routine second-factor
# PROMPTS raise with `capture=False` at their own sites instead - which is the
# whole reason not to just drop 401 from error_log.http_4xx_codes - that allowlist
# is what surfaced the ungated admin SSE route (315 AUTH_REQUIRED in 90 minutes).
# The cost: a genuine MASS expiry - host clock skew, say - no longer shows up
# here. It stays visible in the proxy access log and as user-visible re-login
# churn. Same trade JOB_NOT_FOUND already makes.
_NEVER_CAPTURE_CODES = frozenset({"JOB_NOT_FOUND", "TOKEN_EXPIRED"})


class AppError(Exception):
    """Raise this from any handler/service to produce an envelope response.

    `capture=False` keeps ONE raise site out of the error log where its code
    cannot go on `_NEVER_CAPTURE_CODES` whole: `AUTH_REQUIRED` from a refresh
    with no cookie is every signed-out page load (the SPA's silent refresh),
    while `AUTH_REQUIRED` anywhere else is the signal that surfaced the ungated
    admin SSE route. The response is unchanged."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        capture: bool = True,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.capture = capture


# Two anonymous route families carry a live bearer secret in the PATH itself:
# the public-link token (/api/public/<token>/...) and the 180-day
# manage-notifications token. Anything captured here is persisted to
# `error_log.path`, browsable at /admin/error-log, streamed by the CSV export,
# and rendered into the server_error alert mail - which under
# recipients_mode=custom goes to arbitrary addresses. A raw token would
# therefore outlive the link it opens and hand full download access to whoever
# read the alert (audit 2026-07-30). The query string was already excluded for
# exactly this reason; the path was not.
# API paths whose FOURTH segment is a credential: /api/<x>/<token>/...
_SECRET_PATH_PREFIXES = ("/api/public", "/api/notification-subscriptions")
# ...except these routers under /api/public, which carry their token in the
# body. Collapsing them made secret peek and secret-request peek one
# `/api/public/:token/peek` path and one alert signature, naming a public-link
# route that does not exist. Pinned against the served routes by
# tests/test_error_log_path_redaction.py.
_TOKENLESS_PUBLIC_ROUTERS = frozenset({"secrets", "secret-requests"})

# SPA routes whose next segment is a credential: /<x>/<token>. These arrive
# from the CSP sink and the SPA 404 beacon as browser-supplied document URIs -
# a live public-link token, or a one-hour account-takeover token, in a table an
# admin browses, a CSV anyone can be handed, and every DB backup for 90 days
# (audit #2). Kept in lockstep with frontend/src/router/index.ts by
# tests/test_error_log_path_redaction.py.
_SECRET_SPA_PREFIXES = (
    "/d",
    "/register",
    "/reset-password",
    "/set-password",
    "/verify-email",
    "/confirm-email-change",
    "/cancel-email-change",
    "/manage-notifications",
)


def _redact_path(path: str) -> str:
    """Collapse the token segment of a secret-bearing path to `:token`.

    Keeps the route shape, which is what error triage and the `signature`
    grouping actually need, and drops the credential."""
    for prefix in _SECRET_PATH_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            parts = path.split("/")
            # ["", "api", "public", "<token>", ...] - the 4th element is the secret.
            if len(parts) > 3 and parts[3] and not (prefix == "/api/public" and parts[3] in _TOKENLESS_PUBLIC_ROUTERS):
                parts[3] = ":token"
            return "/".join(parts)
    parts = path.split("/")
    # ["", "d", "<token>", ...] - the segment after a token route's own is the
    # secret, WHEREVER that route sits: behind a site URL saved with a path the
    # mailed /files/d/<token> matches no SPA route and the 404 beacon reports it
    # whole. Anything after the token is a typo'd suffix, not route shape, so it
    # goes too: a mistyped /reset-password/<token>x still carries the token.
    for i, segment in enumerate(parts[:-1]):
        if f"/{segment}" in _SECRET_SPA_PREFIXES and parts[i + 1]:
            return "/".join(parts[: i + 1] + [":token"])
    return path


def _safe_error_message(exc: Exception) -> str:
    """The one-line description that goes into `error_log.message` and into the
    server_error alert email.

    `str()` on a SQLAlchemy error appends the failing statement AND its bound
    parameters: an IntegrityError on user creation rendered as

        (IntegrityError) UNIQUE constraint failed: users.email
        [SQL: INSERT INTO users (email, password_hash, ...) VALUES (?, ...)]
        [parameters: ('victim@corp.example', '$argon2id$v=19$m=65536,...

    - an address and the leading bytes of a password hash, in a table admins
    browse, in the CSV export, in every backup, and in an alert mail that
    `recipients_mode=custom` can point at an external ticketing mailbox (audit
    #2). The same path exposed inbound mail subjects, reset-token hashes and
    encrypted secrets - anything that reaches a failing statement.

    The full traceback still goes to the container log via `logger.exception`,
    keyed by the same `request_id`, where it is operator-only. What is dropped
    here is dropped only from the admin-facing surfaces.
    """
    from sqlalchemy.exc import StatementError

    if isinstance(exc, StatementError):
        orig = getattr(exc, "orig", None)
        args = getattr(orig, "args", ()) or ()
        # The DBAPI error CODE is diagnostic; its message quotes the offending
        # value, so it is not carried.
        code = args[0] if args and isinstance(args[0], int) else None
        name = type(orig).__name__ if orig is not None else type(exc).__name__
        return f"{name} in {type(exc).__name__}" + (f" (db error {code})" if code else "")
    text = str(getattr(exc, "message", None) or exc)
    # Belt and braces for anything that wraps a statement error by hand.
    cut = text.find("[SQL:")
    if cut != -1:
        text = text[:cut].rstrip()
    return text[:500]


def _maybe_enqueue_error_event(request: Request, *, status_code: int, code: str, exc: Exception) -> None:
    """Fire-and-forget: enqueue an error event for the worker to LOG (always, when
    logging is on) and maybe alert. Fully swallowed - this runs on an already-
    failed response and must never add latency or raise a second exception.

    5xx always enqueue. A 4xx enqueues only when capture is on and its status is
    in the allowlist (a cheap cached check), and behind a tighter front guard so
    high-volume 4xx noise can't starve 5xx or flood the queue; the worker
    re-checks the allowlist authoritatively. The real cooldown/cap (for alerts)
    live in the worker."""
    if code in _NEVER_CAPTURE_CODES or getattr(exc, "capture", True) is False:
        return
    try:
        from ..services import error_log, job_queue, rate_limit
        from ..utils.timeutil import utc_now

        if status_code >= 500:
            bucket, limit = "err_alert_enqueue", 30
        elif 400 <= status_code < 500 and error_log.capture_4xx_cached(status_code):
            # Admin-tunable ceiling (Advanced) so scan capture isn't stuck at a hard
            # default; cached, so no per-error DB read. nginx limit_req sheds the rest.
            bucket, limit = "err_alert_enqueue_4xx", error_log.capture_rate_per_min_cached()
        else:
            return
        if not rate_limit.check_ip_allowed(bucket, "global", limit=limit, window_sec=60):
            return
        event = {
            "source": "http",
            "exception_type": type(exc).__name__,
            "message": _safe_error_message(exc),
            "method": request.method,
            # Path only - never the query string (may carry tokens/PII) - and
            # with any secret-bearing segment collapsed (see _redact_path).
            "path": _redact_path(request.url.path),
            "status_code": status_code,
            "code": code,
            "ip": get_client_ip(request),
            "request_id": getattr(request.state, "request_id", None),
            "user_id": getattr(request.state, "user_id", None),
            "auth_via": getattr(request.state, "auth_via", None),
            "at": utc_now().isoformat(),
        }
        job_queue.enqueue("notify_admin_error", event=event)
    except Exception:
        logger.warning("error-event enqueue skipped", exc_info=True)


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)
    # Publish the code to the ASGI scope for middleware that runs OUTSIDE the
    # exception handlers and therefore only ever sees the status. The scan guard
    # needs it: `TOTP_REQUIRED` is a 401 on the ordinary 2FA login, so a
    # brute-force signal that classified on status alone would count every
    # normal login by every 2FA user as a credential-guessing offence.
    # `request.state` is backed by `scope["state"]`, which `RequestId` seeds
    # before ScanGuard wraps the app. The response bytes are untouched.
    request.state.error_code = exc.code
    body: dict[str, Any] = {"error": exc.message, "code": exc.code}
    if exc.details:
        body["details"] = exc.details
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        body["request_id"] = request_id
    _maybe_enqueue_error_event(request, status_code=exc.status_code, code=exc.code, exc=exc)
    return JSONResponse(status_code=exc.status_code, content=body)


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Framework-raised HTTPException (route-not-found 404, method-not-allowed 405,
    a library raising HTTPException(503), …). App code raises AppError; this
    normalises Starlette/FastAPI HTTPExceptions to the same envelope AND funnels
    them through the error-capture path - so an allowlisted route-level 404 (which
    never reaches app_error_handler) gets logged like any other error. Pydantic
    422s use a different exception type and keep FastAPI's default {"detail":[…]}."""
    assert isinstance(exc, StarletteHTTPException)
    status_code = exc.status_code
    code = _HTTP_STATUS_CODES.get(status_code, f"HTTP_{status_code}")
    _maybe_enqueue_error_event(request, status_code=status_code, code=code, exc=exc)
    detail = exc.detail
    body: dict[str, Any] = {
        "error": detail if isinstance(detail, str) and detail else "HTTP error",
        "code": code,
    }
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        body["request_id"] = request_id
    return JSONResponse(status_code=status_code, content=body, headers=getattr(exc, "headers", None))


async def pool_busy_handler(request: Request, _exc: Exception) -> JSONResponse:
    """Every database connection is in use and none came free within
    `DB_POOL_TIMEOUT_SEC`: say so, quickly and retryably. It was an unhandled
    500 after 30 seconds, and writing its error-log row asked for yet another
    connection - so this is deliberately not captured; the warning line and
    `db_pool` in the health check are its trace."""
    request_id = getattr(request.state, "request_id", None)
    logger.warning("database pool exhausted: answered 503 SERVER_BUSY", extra={"request_id": request_id})
    request.state.error_code = "SERVER_BUSY"
    body: dict[str, Any] = {"error": "The server is busy. Please try again in a moment.", "code": "SERVER_BUSY"}
    if request_id:
        body["request_id"] = request_id
    return JSONResponse(status_code=503, content=body, headers={"Retry-After": "2"})


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    # exc_info from the argument, not from `.exception()`: that reads
    # sys.exc_info(), which is set only because Starlette happens to call this
    # handler inside its own `except` (ruff LOG004).
    logger.error("unhandled exception", exc_info=exc, extra={"request_id": request_id})
    _maybe_enqueue_error_event(request, status_code=500, code="INTERNAL_ERROR", exc=exc)
    body: dict[str, Any] = {"error": "Internal server error.", "code": "INTERNAL_ERROR"}
    if request_id:
        body["request_id"] = request_id
    response = JSONResponse(status_code=500, content=body)
    # This handler is served by ServerErrorMiddleware, which sits OUTSIDE every
    # user middleware, so the response never passes through SecurityHeaders or
    # RequestId. Stamp both here (audit #2).
    from ..config import settings as _settings
    from .security_headers import apply_security_headers

    apply_security_headers(response, is_production=_settings.is_production)
    if request_id:
        response.headers["X-Request-Id"] = request_id
    return response
