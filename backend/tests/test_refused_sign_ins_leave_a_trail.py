"""Every refused sign-in writes its `login_attempts` row and `login_failure`
audit (audit B1-13).

Two paths refused without a trace. `/api/auth/webauthn/complete` comes after
/begin has already checked the PASSWORD, so a failing passkey there is the one
signal that someone holds the password and not the key - and it wrote nothing,
while the pending-token completion recorded the same failure. The SSO callback
turned a disabled account and an unknown identity into a log line and a
redirect, where the password path writes `account_disabled` / `unknown_email`.
Neither counts toward the lockout: a credential id is no secret, and the IdP
proved the identity - no secret was guessed.
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.login_attempt import LoginAttempt, LoginOutcome
from app.models.user import User, UserRole

from ._oidc_helpers import sso_sign_in
from ._webauthn_helpers import SoftPasskey, install_challenge_store

PW = "Pass12345678!"


def _attempts(db) -> list[tuple[str | None, str]]:
    db.expire_all()
    return [(a.email, a.outcome) for a in db.query(LoginAttempt).order_by(LoginAttempt.id)]


def _failures(db) -> list[tuple[str | None, dict]]:
    rows = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.login_failure.value).order_by(AuditLog.id)
    return [(r.target_id, r.extra) for r in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("which", "reason"),
    [("forged", "passkey_verify_failed"), ("unregistered", "passkey_unknown_credential")],
)
async def test_a_failed_passkey_after_a_correct_password_is_recorded(db, client, make_user, monkeypatch, which, reason):
    install_challenge_store(monkeypatch)
    u = make_user(email="pk@test.local", role=UserRole.client, password=PW)
    pk = SoftPasskey(u.id)
    pk.store(db, u.id)
    begin = await client.post("/api/auth/webauthn/begin", json={"email": "pk@test.local", "password": PW})
    assert begin.status_code == 200, begin.text
    options = begin.json()["options"]
    before = _attempts(db)

    stranger = SoftPasskey(u.id)
    credential = pk.assertion(options, signer=stranger) if which == "forged" else stranger.assertion(options)
    r = await client.post(
        "/api/auth/webauthn/complete", json={"session": begin.json()["session"], "credential": credential}
    )

    assert r.status_code == 401, r.text
    assert _attempts(db)[len(before) :] == [("pk@test.local", LoginOutcome.bad_passkey.value)]
    assert _failures(db) == [(str(u.id), {"reason": reason, "via": "webauthn"})]
    assert db.query(User).filter(User.id == u.id).one().failed_login_count == 0, "not counted toward the lock"


@pytest.mark.asyncio
async def test_sso_into_a_disabled_account_is_recorded(db, client, make_user, make_provider, monkeypatch):
    p = make_provider()
    u = make_user(email="gone@test.local", role=UserRole.employee)
    u.oidc_provider_id, u.oidc_subject, u.is_disabled = p.id, "sub-gone", True
    db.commit()

    r = await sso_sign_in(client, monkeypatch, p, sub="sub-gone", email="gone@test.local")

    assert "oidc_error=ACCOUNT_DISABLED" in r.headers["location"]
    assert _attempts(db) == [("gone@test.local", LoginOutcome.account_disabled.value)]
    assert _failures(db) == [(str(u.id), {"reason": "account_disabled", "via": "oidc"})]


@pytest.mark.asyncio
async def test_an_sso_identity_with_no_account_is_recorded(db, client, make_provider, monkeypatch):
    p = make_provider()

    r = await sso_sign_in(client, monkeypatch, p, sub="sub-who", email="Who@Test.local")

    assert "oidc_error=OIDC_NO_ACCOUNT" in r.headers["location"]
    assert _attempts(db) == [("who@test.local", LoginOutcome.unknown_email.value)]
    assert _failures(db) == [(None, {"reason": "oidc_no_account", "via": "oidc"})]
