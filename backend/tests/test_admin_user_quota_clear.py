"""Clearing a user's quota through the admin user PATCH (audit B6-02 / F3-02).

The user page's help says "Leave blank or 0 for unlimited", and a blank field
is sent as `quota_bytes: null`. The route passed that on as "not part of this
edit", so the PATCH answered 200, the page said Saved, and the old quota stayed:
a user locked out by QUOTA_EXCEEDED stayed locked out. Only typing 0 worked.
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import User, UserRole

_GB = 1024**3


async def _admin_headers(make_user, login_as) -> dict[str, str]:
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    return {"Authorization": f"Bearer {token}"}


def _capped(db, make_user, quota: int | None = 10 * _GB) -> User:
    target = make_user(email="capped@test.local", role=UserRole.client)
    target.quota_bytes = quota
    db.commit()
    return target


def _quota_audits(db, target: User) -> list[dict]:
    return [
        r.extra["changes"]
        for r in db.query(AuditLog)
        .filter(AuditLog.event_type == AuditEventType.user_updated.value, AuditLog.target_id == str(target.id))
        .order_by(AuditLog.id)
        if "quota_bytes" in (r.extra or {}).get("changes", {})
    ]


@pytest.mark.asyncio
async def test_a_blank_quota_makes_the_user_unlimited(make_user, db, client, login_as):
    headers = await _admin_headers(make_user, login_as)
    target = _capped(db, make_user)

    resp = await client.patch(f"/api/admin/users/{target.id}", json={"quota_bytes": None}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["quota_bytes"] is None
    db.expire_all()
    assert db.get(User, target.id).quota_bytes is None
    assert _quota_audits(db, target) == [{"quota_bytes": None}]


@pytest.mark.asyncio
async def test_an_edit_that_does_not_mention_the_quota_keeps_it(make_user, db, client, login_as):
    """The control: absent still means "not part of this edit"."""
    headers = await _admin_headers(make_user, login_as)
    target = _capped(db, make_user)

    resp = await client.patch(f"/api/admin/users/{target.id}", json={"display_name": "Renamed"}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["quota_bytes"] == 10 * _GB
    assert _quota_audits(db, target) == []


@pytest.mark.asyncio
async def test_zero_still_means_unlimited_and_a_number_still_sets_it(make_user, db, client, login_as):
    headers = await _admin_headers(make_user, login_as)
    target = _capped(db, make_user)

    zero = await client.patch(f"/api/admin/users/{target.id}", json={"quota_bytes": 0}, headers=headers)
    five = await client.patch(f"/api/admin/users/{target.id}", json={"quota_bytes": 5 * _GB}, headers=headers)

    assert zero.json()["quota_bytes"] is None
    assert five.json()["quota_bytes"] == 5 * _GB
    assert _quota_audits(db, target) == [{"quota_bytes": None}, {"quota_bytes": 5 * _GB}]


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", [None, 0])
async def test_unlimited_again_for_an_unlimited_user_audits_nothing(make_user, db, client, login_as, sent):
    """0 is stored as NULL, and comparing the two as numbers recorded a change
    that was none on every save of an unlimited user's page."""
    headers = await _admin_headers(make_user, login_as)
    target = _capped(db, make_user, quota=None)

    resp = await client.patch(f"/api/admin/users/{target.id}", json={"quota_bytes": sent}, headers=headers)

    assert resp.status_code == 200, resp.text
    assert _quota_audits(db, target) == []
    assert db.query(AuditLog).filter(AuditLog.target_id == str(target.id)).count() == 0
