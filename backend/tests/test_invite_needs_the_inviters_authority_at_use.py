"""An invite carries its inviter's authority when it is USED (audit B1-05).

Authority was checked only when the invite was created. A hijacked admin
session's invite to an attacker's address stayed redeemable for its 24 hours
after the responder disabled that admin - and registered an admin. A demoted
admin's admin invite, or an employee's employee invite, did the same.
`invite.may_invite` is the one rule; the invite route and `consume_invite` both
ask it.
"""

from __future__ import annotations

import pytest

from app.models.user import User, UserRole
from app.services import invite as invite_svc

PW = "NewcomerPass123!"


def _invite(db, inviter: User, role: UserRole) -> str:
    _record, plaintext = invite_svc.create_invite(db, email="new@test.local", target_role=role, created_by=inviter)
    db.commit()
    return plaintext


async def _register(client, token: str):
    return await client.post(
        "/api/auth/register-from-invite",
        json={"token": token, "password": PW, "display_name": "Newcomer"},
    )


def _registered(db) -> User | None:
    db.expire_all()
    return db.query(User).filter(User.email == "new@test.local").one_or_none()


@pytest.mark.asyncio
async def test_a_disabled_inviters_invite_no_longer_registers(client, db, make_user):
    admin = make_user(email="hijacked@test.local", role=UserRole.admin)
    token = _invite(db, admin, UserRole.admin)
    admin.is_disabled = True
    db.commit()

    r = await _register(client, token)

    assert (r.status_code, r.json()["code"]) == (404, "INVITE_INVALID")
    assert _registered(db) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("was", "now", "invited"),
    [
        (UserRole.admin, UserRole.employee, UserRole.admin),
        (UserRole.admin, UserRole.employee, UserRole.employee),
        (UserRole.admin, UserRole.client, UserRole.client),
        (UserRole.employee, UserRole.client, UserRole.client),
    ],
)
async def test_a_demoted_inviters_invite_is_held_to_their_new_role(client, db, make_user, was, now, invited):
    inviter = make_user(email="inviter@test.local", role=was)
    token = _invite(db, inviter, invited)
    inviter.role = now
    db.commit()

    r = await _register(client, token)

    assert (r.status_code, r.json()["code"]) == (404, "INVITE_INVALID")
    assert _registered(db) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "invited"),
    [
        (UserRole.admin, UserRole.admin),
        (UserRole.admin, UserRole.employee),
        # Demoted from admin, but an employee may still invite a client.
        (UserRole.employee, UserRole.client),
    ],
)
async def test_an_inviter_who_still_may_invite_it_registers_the_invitee(client, db, make_user, role, invited):
    inviter = make_user(email="inviter@test.local", role=UserRole.admin)
    token = _invite(db, inviter, invited)
    inviter.role = role
    db.commit()

    r = await _register(client, token)

    assert r.status_code == 200, r.text
    assert _registered(db).role == invited


def test_one_rule_for_creating_and_using_an_invite():
    """Who may invite whom, in full - the route and consume_invite ask it."""

    def _u(role, disabled=False):
        return User(role=role, is_disabled=disabled)

    allowed = {
        (inviter, target) for inviter in UserRole for target in UserRole if invite_svc.may_invite(_u(inviter), target)
    }
    assert allowed == {
        (UserRole.admin, UserRole.admin),
        (UserRole.admin, UserRole.employee),
        (UserRole.admin, UserRole.client),
        (UserRole.employee, UserRole.client),
    }
    assert not any(invite_svc.may_invite(_u(r, disabled=True), t) for r in UserRole for t in UserRole)


# ---- the tombstone domain (audit B6-09, handed over by group E) ----------------


@pytest.mark.asyncio
async def test_no_invite_to_the_tombstone_domain(client, db, make_user, login_as):
    from app.models.invite_token import InviteToken

    make_user(email="admin@test.local", role=UserRole.admin, password="AdminPass12345!")
    token, _ = await login_as("admin@test.local", "AdminPass12345!")

    r = await client.post(
        "/api/account/invite",
        json={"email": "Erased-9@Erased.Invalid", "display_name_hint": "N", "target_role": "client"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert (r.status_code, r.json()["code"]) == (400, "INVALID_EMAIL")
    assert db.query(InviteToken).count() == 0
