"""Short-lived signed token for SSE auth.

The browser's ``EventSource`` API cannot attach custom HTTP headers,
only cookies - and our refresh cookie is scoped to ``/api/auth/`` so
it never reaches ``/api/notifications/stream``. Without this token
flow, every SSE connect would 401, and the SPA would burn CPU in a
reconnect storm (the Bell component starts the stream the moment the
user is authenticated).

The pattern is the SSE counterpart to ``services/download_token.py``:
the SPA fetches a short-lived signed token from a bearer-authed
endpoint, then opens the EventSource with ``?token=<token>`` in the
URL. The stream endpoint accepts either the token (browser path) or a
bearer header (curl/CI path).

Token format (compact, URL-safe, mirrors ``download_token``):

    <user_id>.<iat_unix>.<exp_unix>.<sig_base64url>

where sig = HMAC-SHA256(b"sse|<user_id>|<iat_unix>|<exp_unix>", JWT_SECRET).

The issue time is carried because this token is a second bearer credential
for the session, and `users.sessions_invalidated_at` can only be enforced
against something that says when it was minted. Deriving it from `exp - TTL`
would reject tokens minted legitimately AFTER a revoke for the whole TTL.

The ``"sse|"`` domain prefix prevents cross-context confusion if a
future signed-token feature ever uses the same secret with a
different payload shape.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.orm import Session

from ..config import settings
from ..middleware.errors import AppError
from ..models.user import User
from ..utils import signed_token
from ..utils.crypto import constant_time_equals

# 5 minutes. The SPA mints a fresh token on every (re)connect and the
# server closes the stream every 60s by design (see docs/engineering/mail.md). A 2-minute
# TTL used to expire during throttled/background-tab reconnects (browsers
# defer the connect long past the mint), surfacing as a 401 on the stream;
# 5 minutes comfortably outlives that window while staying short-lived.
DEFAULT_TTL_SEC = 300


_now = signed_token.now_epoch
_sign = signed_token.sign


def issue(user_id: int, ttl_sec: int = DEFAULT_TTL_SEC) -> str:
    """Mint a signed SSE token for `user_id` with `ttl_sec` lifetime."""
    iat = _now()
    exp = iat + ttl_sec
    sig = _sign(f"sse|{user_id}|{iat}|{exp}".encode())
    return f"{user_id}.{iat}.{exp}.{sig}"


def verify_full(token: str) -> tuple[int, int]:
    """Parse + verify a token. Returns (user_id, issued_at_epoch).

    Raises AppError(401) on any failure (malformed, expired, or bad signature).
    A token in the pre-2026-08 three-part format fails to parse and so 401s;
    the SPA already re-mints on a stream 401, and the whole population of such
    tokens is at most one TTL old.
    """
    try:
        user_str, iat_str, exp_str, sig = token.split(".", 3)
        user_id = int(user_str)
        iat = int(iat_str)
        exp = int(exp_str)
    except ValueError, AttributeError:
        raise AppError(401, "INVALID_SSE_TOKEN", "Bad SSE token.") from None

    if exp < _now():
        raise AppError(401, "SSE_TOKEN_EXPIRED", "SSE token expired.")

    expected = _sign(f"sse|{user_id}|{iat}|{exp}".encode())
    # Constant-time compare to defeat timing oracles.
    if not constant_time_equals(expected, sig):
        raise AppError(401, "INVALID_SSE_TOKEN", "Bad SSE token.")

    return user_id, iat


def verify(token: str) -> int:
    """Back-compat wrapper: just the user id."""
    return verify_full(token)[0]


def resolve_stream_user(request: Request, db: Session, *, token: str | None, authorization: str | None) -> User:
    """The caller of an SSE stream: a signed `?token=` (EventSource) or an
    `Authorization: Bearer` (curl/CI). The ONE resolver for both streams - they
    sit outside the global gate and each resolved its caller by hand, and the
    mandatory-2FA check landed in one of the two (audit 2026-12-06). The admin
    stream adds its role check on top. Mirrors `_resolve_download_user` in
    routers/files.py."""
    from . import jwt_session

    if token:
        user_id, issued_at = verify_full(token)
        user = db.query(User).filter(User.id == user_id, User.is_disabled.is_(False)).one_or_none()
        if user is None:
            raise AppError(401, "INVALID_SSE_TOKEN", "Bad SSE token.")
        # This token is a second bearer credential for the session, so it has to
        # honour the same revocation mark the access token does. It did not, so
        # "sign out all other sessions" left the revoked device reading the
        # event stream for the rest of the token's life.
        if jwt_session.was_issued_before_revocation(user, issued_at):
            raise AppError(401, "SESSION_REVOKED", "This session was revoked.")
        request.state.user_id = user.id
        request.state.auth_via = "sse_token"
        return user

    if not authorization or not authorization.lower().startswith("bearer "):
        raise AppError(401, "AUTH_REQUIRED", "Authentication required.")
    from .auth import resolve_user_from_access_token

    user = resolve_user_from_access_token(db, authorization.split(" ", 1)[1].strip(), settings)
    request.state.user_id = user.id
    request.state.auth_via = "session"
    # Mirror the global require_2fa_complete gate, the same way
    # files.py::_resolve_download_user does: a user under a mandatory-2FA
    # policy who had not yet enrolled could otherwise read the stream
    # (audit 2026-07-30). The ?token= path needs no check of its own: the
    # token is minted by /stream-token, which is behind the gate.
    from .twofa_policy import is_2fa_required

    if is_2fa_required(db, user):
        raise AppError(
            403,
            "TWOFA_SETUP_REQUIRED",
            "Two-factor authentication is required. Set it up to continue.",
        )
    return user
