"""Rate limiting + per-account lockout.

Two layers:
1. Per-IP fixed window on /api/auth/login (Redis INCR + EXPIRE NX on every
   hit - `_incr_window`).
   Returns 429 RATE_LIMITED when exceeded. Window: 15 minutes. (Fixed, not
   sliding - a burst can straddle two adjacent windows; the per-account
   lockout is the hard stop.)
2. Per-account lockout (DB-backed users.failed_login_count). 5 consecutive
   bad-credential failures → users.locked_until = now + 15 min, warning email
   sent (deduped to one per 6h via users.lockout_email_sent_at).

Successful login resets failed_login_count to 0 and clears locked_until.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from ..config import settings
from ..models.user import User
from ..redis_client import get_redis
from ..utils.client_ip import source_of
from ..utils.crypto import sha256_hex
from ..utils.timeutil import utc_now

if TYPE_CHECKING:
    pass

logger = logging.getLogger("fileheron.rate_limit")

_LOGIN_RATE_WINDOW_S = 15 * 60
_LOCKOUT_THRESHOLD = 5
_LOCKOUT_DURATION = timedelta(minutes=15)
_LOCKOUT_EMAIL_DEDUP = timedelta(hours=6)


# In-process fixed-window fallback used ONLY when Redis is unreachable.
# Without it the per-IP limits fail fully open, leaving credential-stuffing
# from one IP unthrottled during a Redis outage (finding M8). This bounds
# attempts per worker process; it isn't shared across workers (that's what
# Redis is for) but turns "unlimited" into "limit × worker_count".
_local_lock = threading.Lock()
_local_windows: dict[str, tuple[int, float]] = {}  # key -> (count, expiry_monotonic)


def _local_allow(key: str, limit: int, window_sec: int) -> bool:
    if limit <= 0:
        return True
    now = time.monotonic()
    with _local_lock:
        count, expiry = _local_windows.get(key, (0, 0.0))
        if now >= expiry:
            count, expiry = 0, now + window_sec
        count += 1
        _local_windows[key] = (count, expiry)
        # Opportunistic prune so the dict can't grow without bound.
        if len(_local_windows) > 4096:
            for k in [k for k, (_, e) in _local_windows.items() if e <= now]:
                _local_windows.pop(k, None)
    return count <= limit


# ---------------------------------------------------------------------------
# IP rate limiting
# ---------------------------------------------------------------------------


def check_login_ip_allowed(ip: str, limit: int | None = None, window_sec: int | None = None) -> bool:
    """The per-IP login window: `check_ip_allowed` on the ``login`` bucket, with
    the env defaults filled in. Also INCR-s the counter atomically.

    `limit`/`window_sec` let the caller pass admin-tunable values resolved
    from the settings registry (it has the db); both fall back to the env
    defaults when omitted.

    This was a second copy of `check_ip_allowed` with the same Redis key
    (``fh:rl:login:ip:<hash>``) and one difference: no ``limit <= 0`` short
    circuit, so a limit of 0 refused every login instead of disabling the
    window. The registry floor of 1 is what kept that from biting."""
    return check_ip_allowed(
        "login",
        ip,
        settings.RATE_LIMIT_LOGIN if limit is None else limit,
        _LOGIN_RATE_WINDOW_S if window_sec is None else window_sec,
    )


# ---------------------------------------------------------------------------
# Generic per-IP fixed window for non-login auth-adjacent endpoints
# (register-from-invite, forgot-password, verify-email).
# ---------------------------------------------------------------------------
#
# Same shape as the login limit but per-bucket key + per-bucket cap, so a
# slow brute-forcer on register doesn't burn the login budget. The fail-open
# behavior on Redis outage matches the login path: account-level invariants
# (single-use invite token, single-use reset token) still hold.


def _incr_window(redis, key: str, window_sec: int) -> int:
    """Count one hit in a fixed window and return the new count.

    `EXPIRE ... NX` on EVERY hit, not only the first. The window used to get
    its TTL from a single EXPIRE sent when the count was 1: if that one call
    failed (a 2 s socket timeout, Redis restarting between the two commands)
    the key never expired, and that IP or user was refused for good once over
    the limit (audit 2026-11-19). NX sets a TTL only where there is none, so
    the window stays FIXED - a hit never extends it - and a key that lost its
    TTL is repaired by the very next hit, which is also the only time it
    matters."""
    count = int(redis.incr(key))
    redis.expire(key, window_sec, nx=True)
    return count


# Buckets counted per address; every other bucket counts per source
# (`source_of`). The scan guard's offence counters decide a BLOCK of one
# address. `sse_token` (every open tab mints about once a minute) and
# `passkey_signin` (begun from the sign-in page, no secret at stake) guard no
# credential, and pooled by /64 they throttled a dual-stack office.
_PER_ADDRESS_BUCKETS = frozenset({"scanguard", "scanguard_auth", "sse_token", "passkey_signin"})


def _bucket_key(bucket: str, ip: str) -> str:
    if bucket not in _PER_ADDRESS_BUCKETS:
        ip = source_of(ip)
    return f"fh:rl:{bucket}:ip:{sha256_hex(ip)[:16]}"


def check_ip_allowed(bucket: str, ip: str, limit: int, window_sec: int = _LOGIN_RATE_WINDOW_S) -> bool:
    """Return True if `ip` may proceed for this `bucket` under the given limit
    and window. Also INCRs the counter atomically. An IPv6 caller is counted by
    its /64 (`_bucket_key`)."""
    if not ip or limit <= 0:
        return True
    try:
        return _incr_window(get_redis(), _bucket_key(bucket, ip), window_sec) <= limit
    except Exception:
        logger.warning("%s IP rate-limit: Redis unavailable, using in-process fallback", bucket)
        return _local_allow(_bucket_key(bucket, ip), limit, window_sec)


# ---------------------------------------------------------------------------
# Per-identity throttle for re-auth gates (step-up), deliberately NOT the
# lockout below.
# ---------------------------------------------------------------------------
#
# A step-up prompt is guessed by someone who already holds the session, so an
# IP bucket is the wrong key: a stolen token on rotating egress is barely
# throttled, while colleagues behind one NAT share a budget. Keying on the user
# binds the limit to the thing actually under attack.
#
# It must NOT be `record_failure` below. That writes users.locked_until, which
# is read by the LOGIN path - so a hijacked session could deliberately lock the
# real admin out of the login page by failing step-up a few times. That exact
# shape (an auth-failure signal with a blast radius wider than intended) is what
# 2b2117a had to undo in production. This counter locks nothing and expires on
# its own; the worst it does is make the caller wait.


def _user_key(bucket: str, user_id: int) -> str:
    return f"fh:rl:{bucket}:user:{user_id}"


def check_user_allowed(bucket: str, user_id: int, limit: int, window_sec: int = 900) -> bool:
    """True if this user may make another attempt in `bucket`. INCRs the counter.

    Fails OPEN on a Redis outage, like every other limiter here: the thing it
    guards still demands a correct password, so an outage must not make a
    legitimate admin unable to export a backup.
    """
    if not user_id or limit <= 0:
        return True
    try:
        return _incr_window(get_redis(), _user_key(bucket, user_id), window_sec) <= limit
    except Exception:
        logger.warning("%s user rate-limit: Redis unavailable, using in-process fallback", bucket)
        return _local_allow(_user_key(bucket, user_id), limit, window_sec)


def reset_user_window(bucket: str, user_id: int) -> None:
    """Clear the counter after a success, so ordinary use never accumulates."""
    if not user_id:
        return
    try:
        get_redis().delete(_user_key(bucket, user_id))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Per-account lockout
# ---------------------------------------------------------------------------


def is_account_locked(user: User) -> bool:
    if user.locked_until is None:
        return False
    return user.locked_until > utc_now()


def record_failure(db: Session, *, user: User) -> tuple[bool, bool]:
    """Increment failure counter, lock if threshold reached.

    Returns (just_locked, should_send_lockout_email):
    - just_locked: True iff this call transitioned the account to LOCKED.
    - should_send_lockout_email: True iff we crossed the 6h dedup window
      AND this call locked (or was already locked). Caller is responsible
      for sending the email and setting `user.lockout_email_sent_at`.

    Takes a row-level write lock via SELECT … FOR UPDATE so 6 concurrent
    failures serialize through MariaDB and can't all read the same
    pre-increment value (the bypass the audit flagged). SQLite ignores
    FOR UPDATE but is single-threaded in tests, so the same code path
    works in both.
    """
    from . import settings_registry

    threshold = settings_registry.effective(db, settings_registry.K.LOCKOUT_THRESHOLD)
    duration = timedelta(minutes=settings_registry.effective(db, settings_registry.K.LOCKOUT_DURATION_MIN))
    now = utc_now()
    # Re-read user with a row-level write lock so concurrent record_failure
    # calls on the same row serialize.
    db.refresh(user, with_for_update=True)

    # A served lockout starts a fresh count. Only a SUCCESSFUL login used to
    # reset failed_login_count, so once an account had been locked the counter
    # stayed at the threshold forever: the next single wrong password re-locked
    # it immediately, and kept doing so. That turns a 15-minute lockout into a
    # permanent one for a user who mistypes, and lets anyone hold an account
    # locked indefinitely at one attempt per window (audit 2026-07-30).
    if user.locked_until is not None and user.locked_until <= now:
        user.failed_login_count = 0
        user.locked_until = None

    user.failed_login_count = (user.failed_login_count or 0) + 1
    just_locked = False
    if user.failed_login_count >= threshold and not is_account_locked(user):
        user.locked_until = now + duration
        just_locked = True

    should_email = False
    if just_locked:
        last = user.lockout_email_sent_at
        if last is None or (now - last) > _LOCKOUT_EMAIL_DEDUP:
            should_email = True
    db.flush()
    return just_locked, should_email


def record_success(db: Session, *, user: User) -> None:
    """Reset counter + clear lockout on a successful login."""
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = utc_now()
    db.flush()


def mark_lockout_email_sent(db: Session, *, user: User) -> None:
    user.lockout_email_sent_at = utc_now()
    db.flush()
