"""A public link belongs to its SHARE's owner, whoever attached it.

On a share that was approved without a link, only an admin may attach one
(`APPROVAL_REQUIRED` for everyone else). The routes let the share's owner
manage the link, but the service keyed revoking on the link's CREATOR: the
owner's Revoke answered 403 on a link an admin had attached for them, and the
"downloaded" notices went to that admin (audit 2026-12-06, B3-03).
"""

from __future__ import annotations

import pytest

from app.models.notification import Notification, NotificationCategory
from app.models.public_link import PublicLink
from app.models.user import User
from app.services import public_link as public_link_svc

from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World, ticketed


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    return World(db, client, monkeypatch, tmp_path)


def _approved_share_with_an_admins_link(w: World, *, notify: bool = False):
    admin, sender = w.person("admin", ADMIN), w.person("sender", EMPLOYEE)
    share = w.share(sender, to=(w.person("recipient", CLIENT),), approval_was_required=True)
    file = w.file(share)
    created = public_link_svc.create_link(
        w.db, actor=admin, share=share, password=None, download_limit=None, notify_on_download=notify
    )
    w.db.commit()
    return admin, sender, share, file, created.plaintext_token


@pytest.mark.asyncio
async def test_the_owner_revokes_a_link_an_admin_attached(world):
    w = world
    _admin, _sender, share, _file, token = _approved_share_with_an_admins_link(w)
    w.person("colleague", EMPLOYEE)

    # Both manage it from the share page: the URL is there to copy again.
    async def url(who: str) -> str | int:
        r = await w.get(who, f"/api/shares/{share.id}/public-link")
        return r.json()["url"].rsplit("/", 1)[-1] if r.status_code == 200 else r.status_code

    seen = {"admin": token, "sender": token, "colleague": 403, "recipient": 403}
    assert {who: await url(who) for who in seen} == seen

    async def revoke(who: str) -> int:
        return (await w.http.delete(f"/api/shares/{share.id}/public-link", headers=w.as_(who))).status_code

    assert {who: await revoke(who) for who in ("colleague", "recipient")} == {"colleague": 403, "recipient": 403}
    assert await revoke("sender") == 204
    assert w.db.query(PublicLink).filter(PublicLink.share_id == share.id).one().revoked_at is not None


@pytest.mark.asyncio
async def test_the_owner_is_told_of_downloads_through_a_link_an_admin_attached(world):
    w = world
    admin, sender, _share, file, token = _approved_share_with_an_admins_link(w, notify=True)

    r = await w.get(None, ticketed(w.db, token, file.id))
    assert r.status_code == 200, r.text

    def told(user: User) -> int:
        return (
            w.db.query(Notification)
            .filter(
                Notification.user_id == user.id, Notification.category == NotificationCategory.public_link_downloaded
            )
            .count()
        )

    assert (told(sender), told(admin)) == (1, 0)


@pytest.mark.asyncio
async def test_the_owner_is_sent_to_an_admin_not_to_an_approver(world):
    """A non-admin approver cannot attach a link either (403 FORBIDDEN): the
    refusal must name who can."""
    w = world
    sender = w.person("sender", EMPLOYEE)
    share = w.share(sender, approval_was_required=True)
    w.file(share)

    r = await w.post(sender, f"/api/shares/{share.id}/public-link", json={})
    assert (r.status_code, r.json()["code"]) == (409, "APPROVAL_REQUIRED")
    assert "Ask an admin" in r.json()["error"]
