"""An account is erased when it carries the tombstone ADDRESS, never because of
what it is called (audit B6-09).

`is_erased` also matched the display name `[erased]`, which every name writer
accepts. A client who renamed themself `[erased]` made their live account -
email, password and files intact - answer the admin's GDPR erasure with 409
ALREADY_ERASED, refuse every email change, and survive a REPLACE import that
did not mention it, with a warning about an erasure that never happened.
"""

from __future__ import annotations

import pytest

from app.models.user import User, UserRole
from app.services import config_backup as cb
from app.services import erasure
from tests.test_config_backup import _admin

_PASSWORD = "Pass12345678!"


@pytest.mark.asyncio
async def test_a_client_named_erased_is_still_erasable(client, make_user, login_as, db):
    make_user(email="admin@test.local", password=_PASSWORD, role=UserRole.admin)
    person = make_user(email="person@test.local", password=_PASSWORD)
    token, _ = await login_as("person@test.local", _PASSWORD)
    renamed = await client.patch(
        "/api/account/display-name",
        json={"display_name": erasure.ERASED_DISPLAY_NAME},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert renamed.status_code == 200, renamed.text

    admin_token, _ = await login_as("admin@test.local", _PASSWORD)
    resp = await client.post(
        f"/api/admin/users/{person.id}/erase",
        json={"password": _PASSWORD},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert resp.status_code == 200, resp.text
    db.expire_all()
    assert db.get(User, person.id).email == f"erased-{person.id}@erased.invalid"


def test_a_replace_import_purges_a_live_account_whatever_its_name(db):
    actor = _admin(db)
    raw = cb.build_backup(db, categories=["users"], secret_mode="exclude", passphrase=None, include_env=False)
    person = User(email="person@test.local", password_hash="h", display_name=erasure.ERASED_DISPLAY_NAME)
    db.add(person)
    db.commit()

    summary = cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()

    assert summary.purged_users == ["person@test.local"]
    assert db.query(User).filter(User.email == "person@test.local").count() == 0


def test_the_tombstone_is_erased_and_an_address_merely_at_its_domain_is_not():
    assert erasure.is_erased(User(id=7, email="erased-7@erased.invalid", display_name="anything"))
    assert not erasure.is_erased(User(id=7, email="someone@erased.invalid", display_name="Someone"))
