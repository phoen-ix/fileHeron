"""login_stuffing counts an IPv6 source by its /64, not by the address.

The detector grouped failures by the exact `login_attempts.ip` string, so a
stuffer who takes a fresh address inside one /64 for every attempt left one row
per address and never crossed the threshold. It only alerts, so grouping by the
/64 carries none of the scan guard's false-block risk; IPv4 stays per address.
"""

from __future__ import annotations

from datetime import timedelta

from app.models.login_attempt import LoginAttempt, LoginOutcome
from app.services import anomaly
from app.utils.timeutil import utc_now

_NET = "2a01:4f8:c17:1a2b"


def _attempt(db, ip: str, email: str, outcome: LoginOutcome = LoginOutcome.bad_password) -> None:
    db.add(LoginAttempt(email=email, ip=ip, outcome=outcome.value, attempted_at=utc_now()))


def _scan(db, threshold: int = 50):
    db.commit()
    return anomaly.login_stuffing(db, cutoff=utc_now() - timedelta(minutes=15), threshold=threshold)


def test_a_fresh_address_per_attempt_inside_one_64_is_one_source(db):
    for i in range(1, 61):
        _attempt(db, f"{_NET}::{i:x}", f"victim{i}@x")

    findings = _scan(db)
    assert [(f.subject, f.count, f.detail["distinct_emails"]) for f in findings] == [(f"{_NET}::/64", 60, 60)]


def test_an_ipv6_office_signing_in_from_its_64_is_still_excused(db):
    """Privacy addresses give every device its own /128, so an office's
    successes and its typos come from different addresses of one /64."""
    for i in range(1, 61):
        _attempt(db, f"{_NET}::{i:x}", f"staff{i % 5}@x")
    for i in range(100, 140):
        _attempt(db, f"{_NET}::{i:x}", f"staff{i % 5}@x", LoginOutcome.success)

    assert _scan(db) == []


def test_neighbouring_64s_are_separate_sources(db):
    for i in range(1, 31):
        _attempt(db, f"{_NET}::{i:x}", f"victim{i}@x")
        _attempt(db, f"2a01:4f8:c17:1a2c::{i:x}", f"victim{i}@x")

    assert _scan(db) == []


def test_control_ipv4_sources_stay_single_addresses(db):
    for i in range(1, 31):
        _attempt(db, "198.51.100.7", f"victim{i}@x")
        _attempt(db, "198.51.100.8", f"victim{i}@x")
    assert _scan(db) == []

    for i in range(31, 52):
        _attempt(db, "198.51.100.7", f"victim{i}@x")
    assert [(f.subject, f.count) for f in _scan(db)] == [("198.51.100.7", 51)]


def test_rate_limited_rows_count_as_failures_but_not_as_accounts(db):
    """The rows a 429 leaves carry no email: they add to the volume, exactly as
    `COUNT(*)` did, and never to the distinct-account count."""
    for i in range(1, 3):
        _attempt(db, f"{_NET}::{i:x}", f"victim{i}@x")
    for i in range(3, 60):
        _attempt(db, f"{_NET}::{i:x}", None, LoginOutcome.rate_limited)
    assert _scan(db) == [], "two accounts are not stuffing, whatever the volume"

    _attempt(db, f"{_NET}::ff", "victim3@x")
    assert [(f.count, f.detail["distinct_emails"]) for f in _scan(db)] == [(60, 3)]
