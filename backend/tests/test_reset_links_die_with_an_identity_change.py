"""A reset link issued before an identity change dies with it.

Only the link being consumed was ever marked used. An email change (the old
mailbox is no longer trusted), a completed reset and a password change each
revoked the sessions but left every other outstanding link working for the rest
of its hour - so whoever reads the old mailbox, or holds a link from before the
owner secured the account, could still set the password and sign in.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.password_reset_token import PasswordResetToken
from app.models.user import UserRole
from app.services import auth as auth_svc
from app.services import email_change as email_change_svc
from app.utils.crypto import sha256_hex
from app.utils.timeutil import utc_now

PW = "LongCorrectHorse123!"
NEW_PW = "BrandNewHorse456!!"


def _link(db, user) -> str:
    result = auth_svc.begin_password_reset(db, email=user.email, request=None)
    assert result is not None
    db.commit()
    return result[1]


async def _reset(client, token: str):
    return await client.post("/api/auth/reset-password", json={"token": token, "new_password": NEW_PW})


def _assert_spent(response) -> None:
    assert response.status_code == 410, response.text
    assert response.json()["code"] == "RESET_TOKEN_USED"


@pytest.mark.asyncio
async def test_an_email_change_kills_a_link_mailed_to_the_old_address(client, db, make_user, login_as):
    make_user(email="admin@test.local", password=PW, role=UserRole.admin)
    user = make_user(email="departed@test.local", password=PW)
    old_mailbox_link = _link(db, user)
    token, _ = await login_as("admin@test.local", PW)

    moved = await client.post(
        f"/api/admin/users/{user.id}/email",
        json={"new_email": "successor@test.local", "skip_verification": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["applied"] is True

    _assert_spent(await _reset(client, old_mailbox_link))


@pytest.mark.asyncio
async def test_the_set_password_link_the_change_issues_still_works(client, db, make_user, make_provider):
    """The SSO reset mints a set-password link INSIDE the change; it is the one
    link that must survive it."""
    admin = make_user(email="admin@test.local", password=PW, role=UserRole.admin)
    user = make_user(email="sso@test.local", password=PW)
    provider = make_provider()
    user.oidc_provider_id = provider.id
    user.oidc_subject = "sso-sub"
    db.commit()
    stale = _link(db, user)

    outcome = email_change_svc.request_email_change(
        db, target=user, new_email="moved@test.local", initiated_by=admin, request=None, skip_verification=True
    )
    db.commit()
    assert outcome.oidc_reset is True
    assert outcome.set_password_token is not None

    _assert_spent(await _reset(client, stale))
    assert (await _reset(client, outcome.set_password_token)).status_code == 200


@pytest.mark.asyncio
async def test_a_completed_reset_kills_the_other_outstanding_links(client, db, make_user):
    user = make_user(email="alice@test.local", password=PW)
    attacker_link = _link(db, user)
    owner_link = _link(db, user)

    assert (await _reset(client, owner_link)).status_code == 200
    _assert_spent(await _reset(client, attacker_link))


@pytest.mark.asyncio
async def test_a_password_change_kills_an_outstanding_link(client, db, make_user, login_as):
    user = make_user(email="alice@test.local", password=PW)
    link = _link(db, user)
    token, _ = await login_as("alice@test.local", PW)

    changed = await client.post(
        "/api/account/change-password",
        json={"current_password": PW, "new_password": NEW_PW},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert changed.status_code == 200, changed.text

    _assert_spent(await _reset(client, link))


@pytest.mark.asyncio
async def test_an_expired_link_still_says_expired(client, db, make_user, login_as):
    """Only live links are spent: one that had already run out keeps telling
    its holder so, rather than claiming it was used."""
    user = make_user(email="alice@test.local", password=PW)
    link = _link(db, user)
    row = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == sha256_hex(link)).one()
    row.expires_at = utc_now() - timedelta(minutes=1)
    db.commit()
    token, _ = await login_as("alice@test.local", PW)

    changed = await client.post(
        "/api/account/change-password",
        json={"current_password": PW, "new_password": NEW_PW},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert changed.status_code == 200, changed.text

    expired = await _reset(client, link)
    assert expired.status_code == 410
    assert expired.json()["code"] == "RESET_TOKEN_EXPIRED"
