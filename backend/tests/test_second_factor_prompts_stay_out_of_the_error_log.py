"""Asking for the second factor is not an error (audit H2).

Every 2FA sign-in starts with the password alone, which answers 401
TOTP_REQUIRED (or WEBAUTHN_REQUIRED for a passkey holder) so the client can
prompt. Both went into the 4xx error log, one row per sign-in, burying the rows
an admin actually needs. Those two raise sites opt out; `/2fa/complete` with NO
code at all - a broken client, not a prompt - is still captured. Through the
real routes, all three.
"""

from __future__ import annotations

import pytest

from app.models.user_totp import UserTOTP
from app.services import settings as settings_svc
from app.utils.timeutil import utc_now

from ._oidc_helpers import pending_from, sso_sign_in
from ._webauthn_helpers import SoftPasskey, install_challenge_store

PW = "Pass12345678!"


@pytest.fixture
def captured(monkeypatch):
    from app.services import error_log, job_queue, rate_limit

    calls: list[str] = []
    monkeypatch.setattr(job_queue, "enqueue", lambda name, **kw: calls.append(kw["event"]["code"]))
    monkeypatch.setattr(error_log, "capture_4xx_enabled_cached", lambda: True)
    monkeypatch.setattr(error_log, "capture_rate_per_min_cached", lambda: 100)
    monkeypatch.setattr(rate_limit, "check_ip_allowed", lambda *a, **kw: True)
    return calls


def _totp_on(db, user_id: int) -> None:
    db.add(UserTOTP(user_id=user_id, secret_encrypted=b"dummy", enabled_at=utc_now(), last_used_counter=0))
    db.commit()


@pytest.mark.asyncio
async def test_the_totp_prompt_is_not_captured(db, client, make_user, captured):
    u = make_user(email="t@test.local", password=PW)
    _totp_on(db, u.id)

    r = await client.post("/api/auth/login", json={"email": "t@test.local", "password": PW})

    assert (r.status_code, r.json()["code"]) == (401, "TOTP_REQUIRED")
    assert captured == []


@pytest.mark.asyncio
async def test_the_passkey_prompt_is_not_captured(db, client, make_user, monkeypatch, captured):
    install_challenge_store(monkeypatch)
    u = make_user(email="p@test.local", password=PW)
    SoftPasskey(u.id).store(db, u.id)
    settings_svc.set_value(db, key=settings_svc.Keys.PASSKEY_SIGNIN, value="true", actor=None)
    db.commit()

    r = await client.post("/api/auth/login", json={"email": "p@test.local", "password": PW})

    assert (r.status_code, r.json()["code"]) == (401, "WEBAUTHN_REQUIRED")
    assert captured == []


@pytest.mark.asyncio
async def test_completing_with_no_code_at_all_is_still_captured(
    db, client, make_user, make_provider, monkeypatch, captured
):
    p = make_provider()
    u = make_user(email="sso@test.local", password=PW)
    u.oidc_provider_id, u.oidc_subject = p.id, "sub-sso"
    db.commit()
    _totp_on(db, u.id)
    pending, _ = pending_from(
        (await sso_sign_in(client, monkeypatch, p, sub="sub-sso", email="sso@test.local")).headers["location"]
    )

    r = await client.post("/api/auth/2fa/complete", json={"pending_token": pending})

    assert (r.status_code, r.json()["code"]) == (401, "TOTP_REQUIRED")
    assert captured == ["TOTP_REQUIRED"]
