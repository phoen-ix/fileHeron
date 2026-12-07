"""Heuristic anomaly detection (GeoIP-free).

Pure detectors over existing tables - no geolocation, no new dependency. Each
returns a list of `Finding`s; the `anomaly_check` cron dedups + alerts on them.
file:Heron has no real geo (utils/geohash.ip_geohash5 is an IP-prefix *hash*,
not lat/lon), so "multi-network" stands in for impossible-travel: one account's
token used from several distinct networks in a short window.

These are advisory signals: the action is to ALERT an admin. Nothing here blocks
anyone, and no setting makes it.

An earlier version of this note claimed `scan_guard.signal_auth_failure` could
auto-block a source that tripped `login_stuffing`. That was never true: the
signal is a MIDDLEWARE classification over credential-endpoint 401/403s and it
never reads these findings, never requires >= 3 distinct accounts, and cannot see
a Finding at all. The claim was written during the v2.10.0 documentation sweep and
described a wiring that does not exist - the more dangerous kind of stale comment,
because it asserts a control rather than a mechanism (adversarial review, v2.11.0).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models.download_log import DownloadLog
from ..models.login_attempt import LoginAttempt, LoginOutcome
from ..utils.client_ip import source_of
from ..utils.geohash import ip_geohash5

# Credential-stuffing is distinguished from single-account brute force (already
# handled by lockout) by hitting several distinct emails from one IP.
_MIN_DISTINCT_EMAILS = 3


@dataclass(frozen=True)
class Finding:
    type: str  # "mass_download" | "multi_network" | "login_stuffing"
    subject: str  # str(user_id), or an ip / IPv6 /64 - the dedup key
    count: int
    detail: dict = field(default_factory=dict)


def mass_download(db: Session, *, cutoff: datetime, threshold: int) -> list[Finding]:
    """Users whose authenticated downloads since `cutoff` exceed `threshold`."""
    cnt = func.count()
    rows = (
        db.query(DownloadLog.accessed_by_user_id, cnt)
        .filter(
            DownloadLog.accessed_at >= cutoff,
            DownloadLog.accessed_by_user_id.isnot(None),
        )
        .group_by(DownloadLog.accessed_by_user_id)
        .having(cnt > threshold)
        .all()
    )
    return [Finding("mass_download", str(uid), int(n), {"user_id": uid, "downloads": int(n)}) for uid, n in rows]


def multi_network(db: Session, *, cutoff: datetime, threshold: int) -> list[Finding]:
    """Users whose authenticated downloads since `cutoff` come from at least
    `threshold` distinct IP-prefix networks (a session/token-theft proxy). The
    geohash isn't stored, so aggregate in Python over the windowed rows."""
    pairs = (
        db.query(DownloadLog.accessed_by_user_id, DownloadLog.ip)
        .filter(
            DownloadLog.accessed_at >= cutoff,
            DownloadLog.accessed_by_user_id.isnot(None),
        )
        .all()
    )
    by_user: dict[int, set[str]] = {}
    for uid, ip in pairs:
        gh = ip_geohash5(ip)
        if gh and uid is not None:
            by_user.setdefault(uid, set()).add(gh)
    return [
        Finding("multi_network", str(uid), len(nets), {"user_id": uid, "networks": len(nets)})
        for uid, nets in by_user.items()
        if len(nets) >= threshold
    ]


# The LoginAttempt outcomes that mean "a submitted secret was wrong" - what the
# shared-egress RATIO weighs successes against, in `login_stuffing` and in the
# scan guard's `_shared_egress_suppresses` alike: one tuple, so the two
# detectors cannot tell different stories about one address. Counting
# `outcome != success` instead is wrong in the dangerous direction: it sweeps in
# `rate_limited`, `locked`, `account_disabled` and `email_not_verified`, which a
# locked-out office generates in volume, raising the bar its successes must
# clear and withholding the exemption from exactly that office. (The guard's
# offence counter picks the same class of failure out of envelope codes, in
# `scan_guard._COUNTABLE_AUTH_CODES`.)
COUNTABLE_LOGIN_OUTCOMES = (
    LoginOutcome.bad_password.value,
    LoginOutcome.bad_totp.value,
    LoginOutcome.bad_recovery.value,
    LoginOutcome.unknown_email.value,
    # A refused passkey (unknown, bad signature, wrong handle, no UV) is a
    # submitted secret that was wrong, like a bad password (audit B1-13 made
    # /webauthn/complete and the passkey sign-in write it).
    LoginOutcome.bad_passkey.value,
)

# A source is treated as ordinary shared egress when its successes are a
# meaningful share of its traffic. One success against fifty failures is a
# stuffer who got in once; fifty successes against fifty failures is an office.
# Exactly one success used to be enough to suppress ANY volume of failures.
_SHARED_EGRESS_SUCCESS_RATIO = 0.2


def _looks_like_shared_egress(failures: int, successes: int) -> bool:
    """Whether this source's success volume explains its failures."""
    if successes <= 0:
        return False
    return successes >= max(1, failures * _SHARED_EGRESS_SUCCESS_RATIO)


def login_stuffing(db: Session, *, cutoff: datetime, threshold: int) -> list[Finding]:
    """Sources with more than `threshold` failed logins since `cutoff` spread
    across >= `_MIN_DISTINCT_EMAILS` distinct accounts (cross-account stuffing
    that per-account lockout doesn't catch), and with NO successful login in the
    same window.

    A source is an IPv4 address or an IPv6 /64 (`utils/client_ip.source_of`).
    Grouped by the exact address, a stuffer taking a fresh address inside one
    /64 for every attempt left one row per address and never crossed the
    threshold. This only alerts, so the /64 carries none of the scan guard's
    false-block risk.

    That last clause is what separates an attack from an office - but it has to
    be a RATIO, not a presence test. The rationale was always volumetric ("their
    success count is ~zero", "a steady stream of successes"), while the code
    tested `ip not in succeeded`, i.e. a threshold of exactly one. So a single
    success anywhere in the window switched the detector off for that source
    entirely: a stuffer who cracks one account, or who simply holds one valid
    credential of their own, becomes invisible - and stays invisible for the
    whole window, which is `max(15, cadence + overlap)` = ~65 minutes on the
    stock hourly cadence, longer if an admin slows the cron.

    A NAT'd office is still excluded, because that is what a ratio describes:
    many people signing in successfully alongside a few fat-fingered failures.
    What is no longer excluded is a source that is overwhelmingly failures with
    one success in it.

    Two different counts, on purpose. The THRESHOLD counts every non-success row
    (a 429 included), because the per-IP login limiter caps the wrong-secret
    rows near 50 per window, so counting only those would stop this firing at
    the default threshold. The RATIO weighs successes against
    `COUNTABLE_LOGIN_OUTCOMES` only, like the scan guard: an office whose stuck
    client logged sixty `rate_limited` rows beside three typos and ten sign-ins
    is shared egress, not a stuffer.
    """
    cnt = func.count()
    # Counted per (address, account) in SQL and folded into sources here, since
    # SQL has no portable "the /64 of". A row with no email (a 429) adds to the
    # volume, as COUNT(*) did, and never to the accounts.
    failures: dict[str, int] = {}
    wrong_secrets: dict[str, int] = {}
    accounts: dict[str, set[str]] = {}
    for ip, email, outcome, n in (
        db.query(LoginAttempt.ip, LoginAttempt.email, LoginAttempt.outcome, cnt)
        .filter(
            LoginAttempt.attempted_at >= cutoff,
            LoginAttempt.outcome != LoginOutcome.success.value,
            LoginAttempt.ip.isnot(None),
        )
        .group_by(LoginAttempt.ip, LoginAttempt.email, LoginAttempt.outcome)
    ):
        if ip is None:
            continue
        source = source_of(ip)
        failures[source] = failures.get(source, 0) + int(n)
        if outcome in COUNTABLE_LOGIN_OUTCOMES:
            wrong_secrets[source] = wrong_secrets.get(source, 0) + int(n)
        if email is not None:
            accounts.setdefault(source, set()).add(email)
    candidates = {
        source
        for source, n in failures.items()
        if n > threshold and len(accounts.get(source, ())) >= _MIN_DISTINCT_EMAILS
    }
    if not candidates:
        return []
    # COUNT, not a set-membership test - the ratio below needs the volume. Every
    # success in the window rather than the candidates' addresses: an office's
    # devices sign in from other addresses of the same /64.
    successes: dict[str, int] = {}
    for ip, n in (
        db.query(LoginAttempt.ip, cnt)
        .filter(
            LoginAttempt.attempted_at >= cutoff,
            LoginAttempt.outcome == LoginOutcome.success.value,
            LoginAttempt.ip.isnot(None),
        )
        .group_by(LoginAttempt.ip)
    ):
        if ip is None:
            continue
        source = source_of(ip)
        if source in candidates:
            successes[source] = successes.get(source, 0) + int(n)
    return [
        Finding(
            "login_stuffing",
            source,
            n,
            {"ip": source, "failures": n, "distinct_emails": len(accounts[source])},
        )
        for source, n in failures.items()
        if source in candidates
        and not _looks_like_shared_egress(wrong_secrets.get(source, 0), successes.get(source, 0))
    ]
