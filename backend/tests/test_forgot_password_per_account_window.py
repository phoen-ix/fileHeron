"""forgot-password is bounded per ACCOUNT as well as per source address.

Its only bound was the per-IP window, and every request for a known address
minted a token, wrote an audit row and mailed a link - so a caller who rotates
addresses mailed one victim without limit and grew password_reset_tokens without
bound. Past three requests in an hour for one account the route now does
nothing, and still answers the same 200, so the bound tells the caller nothing
about whether the address exists.
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.password_reset_token import PasswordResetToken
from app.services import email as email_svc
from app.services import rate_limit

# Bound at import, before conftest's autouse fixture stubs it per test.
_REAL_CHECK_USER = rate_limit.check_user_allowed


class _FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttls: dict[str, int] = {}

    def incr(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key, ttl, nx=False):
        if not (nx and key in self.ttls):
            self.ttls[key] = ttl
        return True


@pytest.fixture
def account_window(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr(rate_limit, "get_redis", lambda: fake)
    monkeypatch.setattr(rate_limit, "check_user_allowed", _REAL_CHECK_USER)
    return fake


@pytest.fixture
def mailed(monkeypatch):
    sent: list[str] = []

    async def _send(**kwargs):
        sent.append(kwargs["to"])

    monkeypatch.setattr(email_svc, "send_password_reset_email", _send)
    return sent


async def _forgot(client, email: str):
    return await client.post("/api/auth/forgot-password", json={"email": email})


@pytest.mark.asyncio
async def test_a_fourth_request_in_the_hour_mints_and_mails_nothing(client, db, make_user, account_window, mailed):
    victim = make_user(email="victim@test.local")

    answers = [await _forgot(client, "victim@test.local") for _ in range(5)]
    assert [r.status_code for r in answers] == [200] * 5
    assert len({r.content for r in answers}) == 1, "the bound must not be visible in the answer"

    assert db.query(PasswordResetToken).filter(PasswordResetToken.user_id == victim.id).count() == 3
    assert mailed == ["victim@test.local"] * 3
    requested = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.password_reset_requested.value)
    assert requested.count() == 3
    assert set(account_window.ttls.values()) == {3600}, "the window is the reset link's own hour"

    unknown = await _forgot(client, "nobody@test.local")
    assert unknown.status_code == 200
    assert unknown.content == answers[0].content


@pytest.mark.asyncio
async def test_another_account_keeps_its_own_window(client, db, make_user, account_window, mailed):
    make_user(email="victim@test.local")
    make_user(email="bystander@test.local")
    for _ in range(4):
        await _forgot(client, "victim@test.local")

    assert (await _forgot(client, "bystander@test.local")).status_code == 200
    assert mailed.count("bystander@test.local") == 1
