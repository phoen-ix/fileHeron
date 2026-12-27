"""A new account starts with the storage limit the admin set for its role.

Every account started unlimited and a limit existed only per person, set by
hand. With thousands of clients nobody does that, so any client could upload
until the disk pause stopped uploads for everyone. The defaults are three
settings (`accounts.default_quota_*_gb`: clients 5 GB, staff unlimited unless
changed), read wherever an account is CREATED; an account that exists keeps
what it has (owner's decision, 2026-12-27).
"""

from __future__ import annotations

import pytest

from app.models.user import User, UserRole
from app.services import invite as invite_svc
from app.services import quota as quota_svc
from app.services import settings as settings_svc

K = settings_svc.Keys
_GB = 1024**3


async def _admin_headers(make_user, login_as) -> dict[str, str]:
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    return {"Authorization": f"Bearer {token}"}


async def _created_by_admin(client, headers, role: str) -> dict:
    r = await client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "email": f"new-{role}@test.local",
            "display_name": "New Person",
            "password": "FreshPassword123!",
            "target_role": role,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_the_defaults_are_five_gigabytes_for_a_client_and_none_for_staff(db):
    assert quota_svc.default_for_new_account(db, UserRole.client) == 5 * _GB
    assert quota_svc.default_for_new_account(db, UserRole.employee) is None
    assert quota_svc.default_for_new_account(db, UserRole.admin) is None


@pytest.mark.asyncio
async def test_an_account_the_admin_creates_starts_with_its_roles_limit(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    settings_svc.set_value(db, key=K.QUOTA_DEFAULT_EMPLOYEE_GB, value="100", actor=None)
    db.commit()

    made = {role: (await _created_by_admin(client, headers, role))["quota_bytes"] for role in ("client", "employee")}

    assert made == {"client": 5 * _GB, "employee": 100 * _GB}


@pytest.mark.asyncio
async def test_a_person_who_accepts_an_invitation_starts_with_the_limit_of_that_day(client, db, make_user):
    """Read when the account is made, not when the invitation was sent."""
    inviter = make_user(email="emp@test.local", role=UserRole.employee)
    _record, token = invite_svc.create_invite(
        db, email="ada@test.local", target_role=UserRole.client, created_by=inviter
    )
    db.commit()
    settings_svc.set_value(db, key=K.QUOTA_DEFAULT_CLIENT_GB, value="2", actor=None)
    db.commit()

    r = await client.post(
        "/api/auth/register-from-invite",
        json={"token": token, "display_name": "Ada", "password": "FreshPassword123!"},
    )

    assert r.status_code == 200, r.text
    assert db.query(User).filter(User.email == "ada@test.local").one().quota_bytes == 2 * _GB


@pytest.mark.asyncio
async def test_zero_means_unlimited_and_existing_accounts_keep_what_they_have(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    before = await _created_by_admin(client, headers, "client")
    assert before["quota_bytes"] == 5 * _GB

    settings_svc.set_value(db, key=K.QUOTA_DEFAULT_CLIENT_GB, value="0", actor=None)
    db.commit()

    r = await client.post(
        "/api/admin/users",
        headers=headers,
        json={
            "email": "later@test.local",
            "display_name": "Later",
            "password": "FreshPassword123!",
            "target_role": "client",
        },
    )
    assert r.json()["quota_bytes"] is None
    assert db.get(User, before["id"]).quota_bytes == 5 * _GB


@pytest.mark.asyncio
async def test_an_admin_still_sets_one_persons_limit(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    made = await _created_by_admin(client, headers, "client")

    r = await client.patch(f"/api/admin/users/{made['id']}", headers=headers, json={"quota_bytes": 0})

    assert r.status_code == 200, r.text
    assert db.get(User, made["id"]).quota_bytes is None
