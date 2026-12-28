"""Thin httpx wrapper.

One ``ApiClient`` instance per running session. Holds the base URL,
the current bearer token, and an ``httpx.Client`` cookie jar so the
backend's ``fh_refresh`` cookie (path-scoped to ``/api/auth``)
survives between requests.

When a request returns 401, the client tries one ``/api/auth/refresh``
and replays the original. Refresh failure → ``ApiError`` propagates
upward; the UI layer is responsible for bouncing the user back to
the login window and clearing the keyring entry.
"""

from __future__ import annotations

import logging
import ssl
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Optional

import httpx

logger = logging.getLogger("fileheron_client.api.client")

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0, read=120.0)


@dataclass
class ApiError(Exception):
    status_code: int
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    request_id: Optional[str] = None

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"[{self.status_code} {self.code}] {self.message}"

    def localized(self) -> str:
        """The message to show a person, in THEIR language.

        `message` is whatever the backend wrote, and the backend writes English
        - so a German user saw every label around them in German and the error
        itself in English (audit #2). Keyed on the code, which is the stable
        part of the envelope; an unknown code falls back to the server's text
        rather than to nothing.
        """
        from ..i18n import has, t

        if self.code == FIELD_ERRORS:
            return _field_problems_text(self.details.get("fields") or [])
        key = f"errors.{self.code}"
        return t(key, status=self.status_code) if has(key) else (self.message or self.code)


# A request the server refused for its SHAPE (FastAPI's own 422): which fields,
# and what is wrong with each. The client's own code - the server sends none.
FIELD_ERRORS = "FIELD_ERRORS"
_NOT_A_FIELD = {"body", "query", "path", "header", "cookie"}
_REASONS = {
    "missing": "missing",
    "string_too_short": "too_short",
    "too_short": "too_short",
    "string_too_long": "too_long",
    "too_long": "too_long",
}


def field_problems(detail: Any) -> list[dict[str, Any]]:
    """The fields a 422's `detail` names, as `{field, reason, n?}`.

    Each entry also echoes the refused value in `input` and inside `msg` - a
    password included - so only `loc`, `type` and the numeric limit are read."""
    problems: list[dict[str, Any]] = []
    if not isinstance(detail, list):
        return problems
    for entry in detail:
        if not isinstance(entry, dict):
            continue
        loc = entry.get("loc")
        names = [x for x in loc if isinstance(x, str) and x not in _NOT_A_FIELD] if isinstance(loc, list) else []
        if not names or any(p["field"] == names[-1] for p in problems):
            continue
        reason = _REASONS.get(str(entry.get("type")), "invalid")
        problem: dict[str, Any] = {"field": names[-1], "reason": reason}
        ctx = entry.get("ctx")
        limit = (
            ctx.get({"too_short": "min_length", "too_long": "max_length"}.get(reason, ""))
            if isinstance(ctx, dict)
            else None
        )
        if isinstance(limit, int):
            problem["n"] = limit
        problems.append(problem)
    return problems


def _field_problems_text(fields: list[dict[str, Any]]) -> str:
    """ "Please check: Email is not valid; Password needs at least 12 characters"."""
    from ..i18n import has, t

    parts: list[str] = []
    for problem in fields:
        name = str(problem.get("field") or "")
        label = t(f"form_errors.field.{name}") if has(f"form_errors.field.{name}") else name.replace("_", " ")
        reason = str(problem.get("reason") or "invalid")
        if "n" not in problem and reason in ("too_short", "too_long"):
            reason = "invalid"
        parts.append(f"{label} {t(f'form_errors.reason.{reason}', n=problem.get('n', ''))}")
    if not parts:
        return t("errors.HTTP_ERROR", status=422)
    return f"{t('form_errors.intro')} {'; '.join(parts)}"


class SessionExpiredError(ApiError):
    """Raised when a 401 could not be recovered by a token refresh - the
    session is truly dead (revoked refresh token, disabled account, …).

    Subclasses ``ApiError`` so existing ``isinstance(exc, ApiError)`` checks
    in the panels still match (no regression), but the UI's async layer
    intercepts it specifically to bounce the user back to the login overlay
    instead of rendering an inline error on a now-unusable screen."""


def _envelope_from_response(resp: httpx.Response) -> ApiError:
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        # A proxy that answers JSON that is not an envelope (a bare list or
        # string) must not turn the error report itself into an AttributeError.
        body = {}
    code = body.get("code")
    if not isinstance(code, str) or not code:
        # No envelope, so nothing in the body is for a person: a proxy's own
        # 502 page, or FastAPI's 422 `{"detail": [...]}`, which also echoes the
        # value it refused - a passphrase included. Both used to be shown raw
        # (audit 2026-12, C1-10); the code picks a localized text instead.
        if resp.status_code == 422:
            # ... but WHICH field, and why, is for a person: a sign-in with a
            # mistyped address said only "the server answered with an
            # unexpected error" (promotion analysis F-019).
            fields = field_problems(body.get("detail"))
            if fields:
                return ApiError(status_code=422, code=FIELD_ERRORS, message="HTTP 422", details={"fields": fields})
        code = "SERVER_UNAVAILABLE" if resp.status_code in (502, 503, 504) else "HTTP_ERROR"
        return ApiError(status_code=resp.status_code, code=code, message=f"HTTP {resp.status_code}")
    return ApiError(
        status_code=resp.status_code,
        code=code,
        message=body.get("error") or body.get("message") or "",
        details=body.get("details") or {},
        request_id=body.get("request_id"),
    )


def json_or_raise(resp: httpx.Response) -> Any:
    """Parse a (already status-checked) response body as JSON, or raise a
    clear ApiError. The typed wrappers feed this straight into a Pydantic
    model, so a 200 with a non-JSON body (proxy/misconfig) should surface as
    a clean MALFORMED_RESPONSE error rather than a raw ValueError that the
    UI reports as a generic failure (finding C3)."""
    try:
        return resp.json()
    except ValueError as exc:
        raise ApiError(
            status_code=resp.status_code,
            code="MALFORMED_RESPONSE",
            message="Server returned a malformed (non-JSON) response.",
        ) from exc


@lru_cache(maxsize=1)
def _ssl_context() -> ssl.SSLContext:
    """Trust the OS certificate store IN ADDITION TO certifi's bundle.

    httpx verifies against certifi alone. On Windows that ignores the machine's
    Trusted Root store, which is where an organisation's TLS-inspecting proxy
    (and any internal CA) puts its root via group policy - so every browser on
    the laptop reaches the instance and this client alone fails at sign-in with
    CERTIFICATE_VERIFY_FAILED, which reads like a server fault. `ssl`'s default
    context loads that store on Windows and the system bundle elsewhere.

    Additive, deliberately: certifi is loaded on top, so a machine whose store
    is missing a public root is no worse off than before. Verification stays
    ON - this widens who is trusted to include the operator's own CAs, it does
    not weaken the check.

    Chains must end at a root. Python 3.13+ sets VERIFY_X509_PARTIAL_CHAIN, and
    on Windows the store loaded here holds the intermediates Windows caches as
    well, so any of them - one Windows has since distrusted included -
    verified a server on its own (audit 2026-12, C1-13).
    """
    ctx = ssl.create_default_context()  # calls load_default_certs()
    ctx.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:  # pragma: no cover - certifi ships with httpx
        logger.debug("certifi bundle unavailable; using OS trust store only")
    return ctx


class ApiClient:
    """One-per-session HTTP client. Methods return parsed JSON dicts;
    callers wrap them in Pydantic models."""

    def __init__(
        self,
        server_url: str,
        *,
        access_token: Optional[str] = None,
        api_token: Optional[str] = None,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.access_token = access_token
        self.api_token = api_token
        # When the access token runs out (wall clock, so a laptop's sleep
        # counts) and how long it was issued for; None when the server did not
        # say. Read by refresh_ahead.
        self._access_expires_at: Optional[float] = None
        self._access_lifetime: Optional[int] = None
        # (token,) the server last refused to refresh - see _refresh_access_token.
        self._refresh_refused_for: Optional[tuple[Optional[str]]] = None
        # Serialises refreshes across threads - see _refresh_access_token.
        self._refresh_lock = threading.Lock()
        self._http = httpx.Client(
            base_url=self.server_url,
            timeout=DEFAULT_TIMEOUT,
            follow_redirects=False,
            verify=_ssl_context(),
        )

    # ---- lifecycle -----------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ApiClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ---- auth helpers --------------------------------------------------

    def set_access_token(self, token: Optional[str], expires_in: Optional[int] = None) -> None:
        self.access_token = token
        self._access_lifetime = expires_in if token and expires_in and expires_in > 0 else None
        self._access_expires_at = time.time() + self._access_lifetime if self._access_lifetime else None

    @property
    def bearer(self) -> Optional[str]:
        # API token wins when set - never used together.
        return self.api_token or self.access_token

    def _headers(self, extra: Optional[dict[str, str]] = None) -> dict[str, str]:
        h: dict[str, str] = {"Accept": "application/json"}
        if self.bearer:
            h["Authorization"] = f"Bearer {self.bearer}"
        if extra:
            h.update(extra)
        return h

    # ---- request --------------------------------------------------------

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        data: Any = None,
        files: Any = None,
        retry_on_401: bool = True,
        timeout: float | None = None,
    ) -> httpx.Response:
        """Issue a request relative to ``self.server_url``. Auto-handles
        a single 401 → refresh → retry cycle when an access token is in
        play (not for API-token sessions - those never refresh).

        ``timeout`` overrides the client default for this one call. Only set
        it when given - passing ``timeout=None`` to httpx means *infinite*,
        the opposite of what a short-deadline caller (e.g. logout-on-close)
        wants."""
        extra_kw: dict[str, Any] = {}
        if timeout is not None:
            extra_kw["timeout"] = timeout
        # Snapshot BEFORE the call: if this 401s and the token has moved on by
        # the time we look, another thread already refreshed for us.
        token_used = self.access_token
        resp = self._http.request(
            method,
            path,
            json=json,
            params=params,
            data=data,
            files=files,
            headers=self._headers(headers),
            **extra_kw,
        )
        if (
            resp.status_code == 401
            and retry_on_401
            and self.access_token is not None
            and self.api_token is None
            and not path.startswith("/api/auth/")
        ):
            # Try one refresh, then replay. Single-flighted: `token_used` is what
            # this call actually presented, so a thread that lost the race
            # replays instead of rotating the cookie a second time.
            if self._refresh_access_token(token_used):
                return self.request(
                    method,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                    data=data,
                    files=files,
                    retry_on_401=False,
                    timeout=timeout,
                )
            # Refresh was attempted (we had an access token, this isn't an
            # /api/auth call, not an API-token session) but didn't yield a
            # usable token → the session is dead. Signal the UI to return to
            # login rather than letting a raw 401 surface as a panel error.
            raise SessionExpiredError(
                status_code=401,
                code="SESSION_EXPIRED",
                message="Your session expired. Please sign in again.",
            )
        if (
            resp.status_code == 401
            and retry_on_401
            and self.api_token is not None
            and not path.startswith("/api/auth/")
        ):
            # An API token cannot be refreshed, so a 401 on one is final: it was
            # revoked, expired or disabled server-side. As a plain ApiError it
            # left every panel printing inline errors on a screen that could
            # never work again; as SessionExpiredError the global handler
            # returns the user to the login overlay. The envelope's own code and
            # message travel with it, so what a person reads is the server's
            # reason (INVALID_TOKEN, ...), not a generic "session expired".
            env = _envelope_from_response(resp)
            raise SessionExpiredError(
                status_code=401,
                code=env.code,
                message=env.message,
                details=env.details,
                request_id=env.request_id,
            )
        return resp

    def _refresh_access_token(self, seen: Optional[str]) -> Optional[str]:
        """Refresh at most once per expiry, however many threads ask at once.

        Every thread in this process shares one ``httpx.Client`` and therefore
        one ``fh_refresh`` cookie, and a segmented download runs N workers off a
        single access token - so all N 401 within milliseconds of each other and,
        unguarded, all N POST /api/auth/refresh with the same cookie value.
        Server-side that is ``rotate_refresh``, where exactly one wins and the
        rest are either soft-failed (``INVALID_REFRESH``) or - if their read
        lands after the winner committed - taken for a replay of a rotated chain
        link, which revokes EVERY session the user has on every device and files
        a ``refresh_token_reused`` audit row that reads as token theft. On a long
        download that would recur every time the access token expired.

        ``seen`` is the token the caller actually presented. If the current one
        no longer matches it, a sibling thread has already refreshed and this
        caller should simply replay - no second rotation.
        """
        with self._refresh_lock:
            # `seen is None` means the caller presented NOTHING. If a token
            # exists now, a sibling minted it while we queued - which is
            # conclusive, not inconclusive. Requiring `seen is not None` made
            # every such caller opt out of the single-flight and rotate again,
            # which is the redundant rotation this exists to prevent. It is
            # reachable from request() itself: `token_used` is snapshotted
            # BEFORE the call and may be None while the 401 branch re-reads the
            # current value, so the two disagree exactly when a sibling won.
            if self.access_token is not None and self.access_token != seen:
                return self.access_token
            if self._refresh_refused_for == (seen,):
                # The server already refused this session's refresh. N segment
                # workers 401 together, and each re-POSTed the dead cookie -
                # a token reuse each time if it was an already-rotated link
                # (audit 2026-12, C1-07).
                return None
            ref = self._http.post(
                "/api/auth/refresh",
                headers={"Accept": "application/json"},
            )
            if ref.status_code in (401, 403):
                # A verdict: the refresh cookie is revoked, expired or its
                # account disabled. The caller turns None into
                # SessionExpiredError and the UI returns to the login overlay.
                self._refresh_refused_for = (seen,)
                return None
            if ref.status_code != 200:
                # NOT a verdict: a 502/503/504 while the in-app updater restarts
                # the backend, a 429, a proxy error page. Treating these as a
                # dead session signed the user out and paused every transfer for
                # a blip the next request would have survived - the defect the
                # SPA fixed with its expired/unavailable split (api/client.ts
                # RefreshOutcome). Only 401/403 end a session there too.
                raise ApiError(
                    status_code=ref.status_code,
                    code="SERVER_UNAVAILABLE",
                    message="The server did not answer the session refresh; try again shortly.",
                    request_id=_envelope_from_response(ref).request_id,
                )
            # Defensive parse (finding C3): a non-JSON 200 from a misconfigured
            # proxy must not raise here - the caller falls through to a clean
            # re-login prompt.
            try:
                body = ref.json()
            except ValueError:
                return None
            token = body.get("access_token") if isinstance(body, dict) else None
            if not token:
                return None
            lifetime = body.get("expires_in_seconds")
            self.set_access_token(str(token), lifetime if isinstance(lifetime, int) else None)
            return str(token)

    def refresh_ahead(self) -> None:
        """Refresh now if less than half the access token's lifetime is left.

        For a request the server authorises only once the whole body is in: a
        direct upload is a multipart form, which FastAPI reads before it runs
        any dependency, so an expired token came back as a 401 after every byte
        had been sent, and the replay sent them all again - up to 100 MB per
        file after a coffee break (audit 2026-12, C1-08). Half the lifetime,
        not a fixed margin: the token has to outlive the upload, not just its
        start. The 401 replay in request() stays the fallback.

        A dead session raises SessionExpiredError before a byte is sent; a
        refresh the server did not answer (SERVER_UNAVAILABLE) is let go, since
        the current token may still last."""
        seen = self.access_token
        expires_at, lifetime = self._access_expires_at, self._access_lifetime
        if self.api_token is not None or seen is None or expires_at is None or not lifetime:
            return
        if expires_at - time.time() > lifetime / 2:
            return
        try:
            self.refresh_bearer(seen)
        except SessionExpiredError:
            raise
        except ApiError:
            return

    def refresh_bearer(self, seen: Optional[str] = None) -> str:
        """Refresh the access token for a call site that cannot use request().

        Byte transfers stream their responses, so they issue requests straight
        against the transport and never pass through request()'s
        401 -> refresh -> replay. They also snapshotted the Authorization
        header once, at kick-off - so any transfer outliving the access token
        (15 minutes by default, and the server can lower it) died mid-flight.
        Worse, it surfaced as a transport error rather than SessionExpiredError,
        so the UI never offered a re-login and the user just saw a failed
        download.

        Returns the new header value. Raises SessionExpiredError if the session
        is genuinely gone, which is what the UI listens for.

        `seen` is what this caller presented (a bare token or a full
        "Bearer <tok>" value). Supplying it is what makes N parallel download
        segments share ONE refresh - see _refresh_access_token.
        """
        if self.api_token is not None:
            # API tokens do not expire and cannot be refreshed, so a 401 on one
            # is a real authorisation failure, not an expiry.
            raise SessionExpiredError(
                status_code=401,
                code="SESSION_EXPIRED",
                message="This API token is no longer accepted.",
            )
        # Callers hand us whatever they presented - a bare token from request(),
        # or a whole "Bearer <tok>" header value from the transfer call sites.
        # Compare like with like or the short-circuit never matches and every
        # segment rotates anyway.
        if seen and seen.lower().startswith("bearer "):
            seen = seen.split(" ", 1)[1].strip()
        token = self._refresh_access_token(seen)
        if not token:
            raise SessionExpiredError(
                status_code=401,
                code="SESSION_EXPIRED",
                message="Your session expired. Please sign in again.",
            )
        return f"Bearer {token}"

    def refresh_bearer_header(self, seen: Optional[str] = None) -> dict:
        """`refresh_bearer` as a header dict, for the byte-transfer call sites.

        Pass `seen` - the Authorization value this worker actually sent - so
        parallel segments sharing one expired token refresh once between them
        instead of once each.
        """
        return {"Authorization": self.refresh_bearer(seen)}

    def auth_header(self) -> dict:
        """Current Authorization header, read fresh.

        Call sites must not cache this: the whole defect was a value snapshot
        taken once at kick-off.
        """
        return {"Authorization": f"Bearer {self.bearer}"} if self.bearer else {}

    def request_or_raise(
        self,
        method: str,
        path: str,
        *,
        expected: int = 200,
        **kwargs: Any,
    ) -> Any:
        resp = self.request(method, path, **kwargs)
        if resp.status_code != expected:
            raise _envelope_from_response(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        # Non-JSON body on a success status → clean error, not raw bytes.
        # The old `return resp.content` fallback handed callers bytes that
        # they then fed to model_validate()/[...] (finding C3/C4).
        return json_or_raise(resp)
