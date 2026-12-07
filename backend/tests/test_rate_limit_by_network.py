"""A per-source limit counts an IPv6 caller by its /64, not by the address.

The limiter keyed on the full /128, so every fresh address inside one /64 - a VPS
customer holds 2^64 of them - started a fresh window: forgot-password mailed a
victim without bound and the login limiter never engaged against a spray. One
subscriber is a /64, so that is the unit the limiter counts. The scan guard's
offence counters stay per address: they decide a BLOCK of one address, and a /64
is not a tenancy boundary at the hosts it meets (docs/engineering/scan-guard.md).
So do the stream-token and passkey sign-in windows, which guard no credential
and, pooled, throttled a dual-stack office sharing one /64.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.models.ip_block import IpBlock
from app.services import rate_limit
from app.services import scan_guard as sg

# Bound at import, before conftest's autouse fixture stubs the limiter per test.
_REAL_CHECK_IP = rate_limit.check_ip_allowed

# Global unicast (Hetzner), so the scan guard may count it; RFC 3849's
# 2001:db8::/32 is not global and the guard would ignore it.
_NET = "2a01:4f8:c17:1a2b"


class _FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key, ttl, nx=False):
        return True

    def delete(self, *keys):
        for key in keys:
            self.counts.pop(key, None)
        return len(keys)


@pytest.fixture
def real_limiter(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(rate_limit, "get_redis", lambda: fake)
    monkeypatch.setattr("app.redis_client.get_redis", lambda: fake)
    monkeypatch.setattr(rate_limit, "check_ip_allowed", _REAL_CHECK_IP)
    return fake


async def _forgot_from(app, ip: str):
    async with AsyncClient(transport=ASGITransport(app=app, client=(ip, 40000)), base_url="http://test") as ac:
        return await ac.post("/api/auth/forgot-password", json={"email": "victim@test.local"})


@pytest.mark.asyncio
async def test_fresh_addresses_inside_one_64_share_the_forgot_password_window(app_with_db, real_limiter, make_user):
    make_user(email="victim@test.local")

    statuses = [(await _forgot_from(app_with_db, f"{_NET}::{i:x}")).status_code for i in range(1, 6)]
    assert statuses == [200, 200, 200, 429, 429], "each fresh /128 started a window of its own"

    assert (await _forgot_from(app_with_db, "2a01:4f8:c17:1a2c::1")).status_code == 200, (
        "the neighbouring /64 is another subscriber with its own window"
    )


@pytest.mark.parametrize("bucket", ["login", "forgot", "register", "twofa_complete", "setup_admin"])
def test_the_anonymous_credential_windows_are_shared_across_the_64(bucket):
    """The windows a credential guesser spends stay pooled per /64."""
    first = f"{_NET}:aaaa:bbbb:cccc:1"
    assert rate_limit._bucket_key(bucket, first) == rate_limit._bucket_key(bucket, f"{_NET}::ffff")
    assert rate_limit._bucket_key(bucket, first) != rate_limit._bucket_key(bucket, "2a01:4f8:c17:1a2c::1")


async def _spend_until_refused(app, ip: str, call, limit: int) -> list[int]:
    async with AsyncClient(transport=ASGITransport(app=app, client=(ip, 40000)), base_url="http://test") as ac:
        return [(await call(ac)).status_code for _ in range(limit + 1)]


async def _status_from(app, ip: str, call) -> int:
    async with AsyncClient(transport=ASGITransport(app=app, client=(ip, 40000)), base_url="http://test") as ac:
        return (await call(ac)).status_code


@pytest.mark.asyncio
async def test_a_64_neighbour_keeps_its_own_stream_token_window(app_with_db, real_limiter, make_user, login_as):
    """Every open tab mints a stream token about once a minute (the server ends
    a stream at 60 s), and a dual-stack office is one /64: pooled, more than 120
    open tabs there got steady 429s and live notifications fell back to the slow
    retry. It is an authenticated backstop - the per-user stream cap is the real
    bound - so pooling added nothing."""
    make_user(email="tabs@test.local", password="LongCorrectHorse123!")
    token, _ = await login_as("tabs@test.local", "LongCorrectHorse123!")

    async def mint(ac):
        return await ac.get("/api/notifications/stream-token", headers={"Authorization": f"Bearer {token}"})

    desk = await _spend_until_refused(app_with_db, f"{_NET}::a", mint, 120)
    assert set(desk[:-1]) == {200} and desk[-1] == 429, "the window is not live"
    assert await _status_from(app_with_db, f"{_NET}::b", mint) == 200, "a /64 neighbour shared the desk's window"


@pytest.mark.asyncio
async def test_a_64_neighbour_keeps_its_own_passkey_signin_window(app_with_db, real_limiter, monkeypatch):
    """Begun from the sign-in page before anyone is known. A credential id is no
    secret and no passkey failure counts toward a lockout, so pooling an
    office's /64 only throttled its sign-in page."""
    from app.config import settings

    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN", 1)  # three ceremonies per sign-in attempt

    async def begin(ac):
        return await ac.post("/api/auth/passkey/begin")

    desk = await _spend_until_refused(app_with_db, f"{_NET}::a", begin, 3)
    assert 429 not in desk[:-1] and desk[-1] == 429, f"the window is not live: {desk}"
    assert await _status_from(app_with_db, f"{_NET}::b", begin) != 429, "a /64 neighbour shared the desk's window"


def test_ipv4_addresses_keep_a_window_each(real_limiter):
    for _ in range(3):
        assert _REAL_CHECK_IP("forgot", "198.51.100.7", limit=3, window_sec=900) is True
    assert _REAL_CHECK_IP("forgot", "198.51.100.7", limit=3, window_sec=900) is False
    assert _REAL_CHECK_IP("forgot", "198.51.100.8", limit=3, window_sec=900) is True


def test_non_address_subjects_are_left_alone(real_limiter):
    """Some buckets key on a user id or a constant rather than an address."""
    assert _REAL_CHECK_IP("secret_create", "u7", limit=1, window_sec=60) is True
    assert _REAL_CHECK_IP("secret_create", "u7", limit=1, window_sec=60) is False
    assert _REAL_CHECK_IP("secret_create", "u8", limit=1, window_sec=60) is True


@pytest.mark.parametrize(
    "signal,threshold_of",
    [(sg.SIGNAL_PROBE_PATH, "threshold"), (sg.SIGNAL_AUTH_FAILURE, "auth_threshold")],
)
def test_the_scan_guards_offence_counters_stay_per_address(signal, threshold_of, db, real_limiter):
    """A source at its threshold and one offence from its /64 neighbour block
    nobody; pooled, the neighbour's single offence would have crossed it and
    blocked an address that did one thing."""
    from app.services import settings as settings_svc

    for key, value in (
        (settings_svc.Keys.SCAN_GUARD_ENABLED, "true"),
        (settings_svc.Keys.SCAN_GUARD_SIGNAL_PROBE_PATH, "true"),
        (settings_svc.Keys.SCAN_GUARD_SIGNAL_AUTH_FAILURE, "true"),
        (settings_svc.Keys.SCAN_GUARD_WATCHLIST, "false"),
    ):
        settings_svc.set_value(db, key=key, value=value, actor=None)
    db.commit()
    sg.reset_cache()
    threshold = int(sg.snapshot()[threshold_of])

    scanner, neighbour = f"{_NET}::1", f"{_NET}::2"
    try:
        for _ in range(threshold):
            sg.note_offence(scanner, signal, "/api/auth/login")
        sg.note_offence(neighbour, signal, "/api/auth/login")
        assert db.query(IpBlock).count() == 0

        # Positive control: the counter is live - the scanner's own next offence blocks it.
        sg.note_offence(scanner, signal, "/api/auth/login")
        assert [row.subject for row in db.query(IpBlock).all()] == [scanner]
    finally:
        sg.reset_cache()
