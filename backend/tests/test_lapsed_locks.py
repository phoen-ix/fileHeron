"""A lock's end is shown only while the lock holds (audit 2026-12, Tier 3).

Nothing clears `locked_until` when a public link's or a secret recipient's
lock lapses, and both owner views sent it as stored: a link locked once read
"Locked ... unlocks <a past time>" in the share page for good, and a secret's
sender saw "locked until <a past date>" in the web app and the desktop client.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.public_link import PublicLink
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.utils.timeutil import utc_now

from ._secret_helpers import PW, enable, h, send


@pytest.mark.asyncio
async def test_a_public_link_reads_locked_only_while_it_is(make_user, db, client, login_as):
    owner = make_user(email="s@test.local", role=UserRole.employee, password=PW)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, subject="t", state=ShareState.active)
    db.add(share)
    db.commit()
    token, _ = await login_as(owner.email, PW)
    created = await client.post(
        f"/api/shares/{share.id}/public-link", json={"notify_on_download": False}, headers=h(token)
    )
    assert created.status_code == 201, created.text
    link = db.query(PublicLink).filter(PublicLink.share_id == share.id).one()

    async def shown():
        r = await client.get(f"/api/shares/{share.id}/public-link", headers=h(token))
        assert r.status_code == 200, r.text
        return r.json()["locked_until"]

    link.locked_until = utc_now() + timedelta(minutes=10)
    db.commit()
    assert await shown() is not None
    link.locked_until = utc_now() - timedelta(minutes=1)
    db.commit()
    assert await shown() is None


@pytest.mark.asyncio
async def test_a_secret_recipient_reads_locked_only_while_it_is(make_user, db, client, login_as):
    enable(db)
    sender = make_user(email="s@test.local", role=UserRole.employee, password=PW)
    reader = make_user(email="r@test.local", role=UserRole.employee, password=PW)
    created = send(db, sender, users=(reader,))
    rec = created.secret.recipients[0]
    token, _ = await login_as(sender.email, PW)

    async def shown():
        r = await client.get(f"/api/secrets/{created.secret.id}", headers=h(token))
        assert r.status_code == 200, r.text
        return r.json()["recipients"][0]["locked_until"]

    rec.locked_until = utc_now() + timedelta(minutes=10)
    db.commit()
    assert await shown() is not None
    rec.locked_until = utc_now() - timedelta(minutes=1)
    db.commit()
    assert await shown() is None
