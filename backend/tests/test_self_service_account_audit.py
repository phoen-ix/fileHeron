"""What a user does to their own account is audited as theirs (audit B1-14), and
`immediate` email-change mode trusts admins only (audit B1-02).

B1-14: ending one of your own sessions, or every other one, wrote no audit row
- the admin investigating a stolen session found an unexplained
`sessions_invalidated_at` and nothing saying when or from where. And a
self-service email change on an SSO-linked account (reset_setpw) logged
`forced_by_admin: true` for a password reset no admin performed.

B1-02: `immediate` mode applied a SELF-service change at once and marked the
new address verified, so a user could claim an address they do not own -
shares sent to it reached them, and its owner's SSO sign-in auto-linked into
their account. A self-service change now always proves the new address.
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.email_change_token import EmailChangeToken
from app.models.refresh_token import RefreshToken
from app.models.user import User, UserRole
from app.services import email_change as ec
from app.services import settings as settings_svc

PW = "UserPass12345!"


def _rows(db, event: AuditEventType) -> list[AuditLog]:
    db.expire_all()
    return db.query(AuditLog).filter(AuditLog.event_type == event.value).order_by(AuditLog.id).all()


def _policy(db, *, mode: str, oidc_mode: str | None = None) -> None:
    settings_svc.set_value(db, key=settings_svc.Keys.EMAIL_CHANGE_VERIFICATION_MODE, value=mode, actor=None)
    settings_svc.set_value(db, key=settings_svc.Keys.EMAIL_CHANGE_SELF_SERVICE, value="true", actor=None)
    if oidc_mode:
        settings_svc.set_value(db, key=settings_svc.Keys.EMAIL_CHANGE_OIDC_MODE, value=oidc_mode, actor=None)
    db.commit()


# ---- B1-14: session revokes ----------------------------------------------------


@pytest.mark.asyncio
async def test_ending_one_of_your_sessions_is_audited(make_user, db, client, login_as):
    u = make_user(email="s@test.local", role=UserRole.client, password=PW)
    await login_as("s@test.local", PW)  # the session to end
    token, _ = await login_as("s@test.local", PW)
    other = db.query(RefreshToken).filter(RefreshToken.user_id == u.id).order_by(RefreshToken.id).first()

    r = await client.delete(f"/api/auth/sessions/{other.id}", headers={"Authorization": f"Bearer {token}"})
    again = await client.delete(f"/api/auth/sessions/{other.id}", headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 204, r.text
    assert again.status_code == 204, again.text
    rows = _rows(db, AuditEventType.refresh_token_self_revoked)
    assert [(x.actor_user_id, x.target_type, x.target_id, x.extra) for x in rows] == [
        (u.id, "refresh_token", str(other.id), {"reason": "self_revoked"})
    ], "one row, for the revoke that ended something"


@pytest.mark.asyncio
async def test_signing_out_every_other_session_is_audited_with_the_count(make_user, db, client, login_as):
    u = make_user(email="o@test.local", role=UserRole.client, password=PW)
    await login_as("o@test.local", PW)
    await login_as("o@test.local", PW)
    token, _ = await login_as("o@test.local", PW)

    r = await client.post("/api/auth/sessions/revoke-others", headers={"Authorization": f"Bearer {token}"})

    assert r.status_code == 200 and r.json()["revoked"] == 2, r.text
    rows = _rows(db, AuditEventType.refresh_token_self_revoked)
    assert [(x.actor_user_id, x.target_type, x.target_id, x.extra) for x in rows] == [
        (u.id, "user", str(u.id), {"count": 2, "reason": "self_revoked_others"})
    ]


# ---- B1-14: who forced the password reset --------------------------------------


def _forced_by_admin(db, user_id: int) -> list[bool]:
    return [
        x.extra["forced_by_admin"]
        for x in _rows(db, AuditEventType.password_reset_requested)
        if x.target_id == str(user_id) and "forced_by_admin" in (x.extra or {})
    ]


def test_a_self_service_change_does_not_log_an_admin_reset(make_user, make_provider, db):
    _policy(db, mode="verify_new", oidc_mode="reset_setpw")
    u = make_user(email="sso@test.local", role=UserRole.client)
    u.oidc_provider_id, u.oidc_subject = make_provider().id, "sub-1"
    db.commit()

    out = ec.request_email_change(db, target=u, new_email="new@test.local", initiated_by=u, request=None)
    ec.confirm_email_change(db, token=out.new_token, request=None)
    db.commit()

    assert _forced_by_admin(db, u.id) == [False]


def test_an_admin_change_still_logs_the_admin_reset(make_user, make_provider, db):
    _policy(db, mode="immediate", oidc_mode="reset_setpw")
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    u = make_user(email="sso@test.local", role=UserRole.client)
    u.oidc_provider_id, u.oidc_subject = make_provider().id, "sub-1"
    db.commit()

    ec.request_email_change(db, target=u, new_email="new@test.local", initiated_by=admin, request=None)
    db.commit()

    assert _forced_by_admin(db, u.id) == [True]


# ---- B1-02: `immediate` is the admin's mode ------------------------------------


@pytest.mark.asyncio
async def test_a_self_service_change_in_immediate_mode_still_proves_the_address(make_user, db, client, login_as):
    _policy(db, mode="immediate")
    u = make_user(email="me@test.local", role=UserRole.client, password=PW)
    token, _ = await login_as("me@test.local", PW)

    r = await client.post(
        "/api/account/email",
        json={"new_email": "someone.else@test.local", "current_password": PW},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["applied"] is False
    db.expire_all()
    assert db.query(User).filter(User.id == u.id).one().email == "me@test.local"
    pending = db.query(EmailChangeToken).filter(EmailChangeToken.user_id == u.id).one()
    assert pending.new_email == "someone.else@test.local"


def test_an_admin_change_in_immediate_mode_still_applies_at_once(make_user, db):
    _policy(db, mode="immediate")
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    u = make_user(email="old@test.local", role=UserRole.client)

    out = ec.request_email_change(db, target=u, new_email="new@test.local", initiated_by=admin, request=None)
    db.commit()

    assert (out.applied, out.mode) == (True, "immediate")
    db.refresh(u)
    assert (u.email, u.email_verified) == ("new@test.local", True)


# ---- the tombstone domain (audit B6-09, handed over by group E) ----------------


@pytest.mark.parametrize("by_admin", [False, True])
def test_no_email_change_onto_the_tombstone_domain(make_user, db, by_admin):
    from app.middleware.errors import AppError

    _policy(db, mode="immediate")
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    u = make_user(email="live@test.local", role=UserRole.client)

    with pytest.raises(AppError) as e:
        ec.request_email_change(
            db, target=u, new_email="Erased-9@Erased.Invalid", initiated_by=admin if by_admin else u, request=None
        )

    assert (e.value.status_code, e.value.code) == (400, "INVALID_EMAIL")
    db.rollback()
    assert db.query(User).filter(User.id == u.id).one().email == "live@test.local"
