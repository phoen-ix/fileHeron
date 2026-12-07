"""A held share whose exact expiry passed is extended at the route, then approved.

`approve_share` refuses a passed expiry and tells the approver to ask the
sender to extend it; the share page offers that edit only now (F2-03), through
the same `PATCH /api/shares/{id}` as a live share. Pinned at the route, with
the people who may not make the edit beside the ones who may.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.share import ShareState
from app.services import settings as settings_svc
from app.services import share_approval as approval_svc
from app.utils.timeutil import utc_now

from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World

K = settings_svc.Keys


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    return World(db, client, monkeypatch, tmp_path)


@pytest.mark.asyncio
async def test_the_sender_extends_a_held_share_past_its_expiry_and_it_can_be_approved(world):
    w = world
    w.person("admin", ADMIN)
    sender, reviewer = w.person("sender", EMPLOYEE), w.person("reviewer", EMPLOYEE)
    recipient = w.person("recipient", CLIENT)
    w.setting(K.SHARE_APPROVAL_ENABLED, "true")
    w.setting(K.SHARE_APPROVAL_APPROVER_USERS, str([reviewer.id]))
    share = w.share(sender, to=(recipient,), state=ShareState.pending_approval, approval_was_required=True)
    w.file(share)
    share.expires_at = utc_now() - timedelta(hours=1)
    w.db.commit()

    async def approve():
        w.db.expire_all()
        fingerprint = approval_svc.content_fingerprint(w.db, w.db.get(type(share), share.id))
        return await w.post("reviewer", f"/api/shares/{share.id}/approve", json={"content_fingerprint": fingerprint})

    refused = await approve()
    assert (refused.status_code, refused.json()["code"]) == (409, "SHARE_EXPIRY_PASSED")

    later = (utc_now() + timedelta(days=7)).isoformat()
    for who in ("reviewer", "recipient"):
        r = await w.http.patch(f"/api/shares/{share.id}", headers=w.as_(who), json={"expires_at": later})
        assert (r.status_code, r.json()["code"]) == (403, "FORBIDDEN"), who
    for who in ("admin", "sender"):
        r = await w.http.patch(f"/api/shares/{share.id}", headers=w.as_(who), json={"expires_at": later})
        assert r.status_code == 200, (who, r.text)
        assert r.json()["state"] == "pending_approval"

    approved = await approve()
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "active"
