"""`share.can_fetch_files` - the share page's `viewer_can_fetch_files` - says
yes exactly when the byte routes serve the viewer (audit F2-14).

The page offered Download, Preview and "Download all (ZIP)" to everyone who may
see it, and an approver may see a held share they may not open: with "approvers
may open files" off, every click answered 403. Asked of the route, not of the
rule, for every person beside the one who is refused.
"""

from __future__ import annotations

import pytest

from app.models.file import FileApprovalState
from app.models.share import ShareState
from app.models.user import User
from app.services import settings as settings_svc
from app.services import share as share_svc

from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World

K = settings_svc.Keys


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    return World(db, client, monkeypatch, tmp_path)


def _cast(w: World) -> None:
    w.person("admin", ADMIN)
    w.person("sender", EMPLOYEE)
    w.person("reviewer", EMPLOYEE)  # an approver who is NOT an admin
    w.person("colleague", EMPLOYEE)
    w.person("recipient", CLIENT)


def _approval(w: World, *, content_review: bool) -> None:
    w.setting(K.SHARE_APPROVAL_ENABLED, "true")
    w.setting(K.SHARE_APPROVAL_APPROVER_MODE, "admins_only")
    w.setting(K.SHARE_APPROVAL_SCOPE, "all")
    w.setting(K.SHARE_APPROVAL_APPROVER_USERS, str([w.people["reviewer"].id]))
    w.setting(K.SHARE_APPROVAL_ALLOW_CONTENT_REVIEW, "true" if content_review else "false")


async def _served(w: World, who: str, share, file) -> bool:
    """The routes' answer: both the file link and the ZIP link were followed to bytes."""
    s = await w.surfaces(who, share, file)
    assert (s["link"] == 200) == (s["zip_link"] == 200), (who, s)
    return s["link"] == 200


async def _agrees(w: World, share, file) -> dict[str, bool]:
    out = {}
    for who in w.people:
        w.db.expire_all()
        said = share_svc.can_fetch_files(w.db, user=w.db.get(User, w.people[who].id), share=share)
        assert said == await _served(w, who, share, file), who
        # ... and the share page carries that answer, so the SPA offers exactly
        # the buttons the routes honour.
        page = await w.get(who, f"/api/shares/{share.id}")
        if page.status_code == 200:
            assert page.json()["viewer_can_fetch_files"] is said, who
        out[who] = said
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("content_review", [True, False])
async def test_a_held_share(world, content_review):
    w = world
    _cast(w)
    _approval(w, content_review=content_review)
    share = w.share(
        w.people["sender"], to=(w.people["recipient"],), state=ShareState.pending_approval, approval_was_required=True
    )
    file = w.file(share)

    said = await _agrees(w, share, file)
    # Not vacuous: the reviewer is the one the page used to mislead.
    assert said["reviewer"] is content_review
    assert said["recipient"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("content_review", [True, False])
async def test_a_live_share_with_added_files_awaiting_review(world, content_review):
    w = world
    _cast(w)
    _approval(w, content_review=content_review)
    share = w.share(w.people["sender"], to=(w.people["recipient"],), approval_was_required=True)
    approved = w.file(share)
    w.file(share, "added.txt", approval=FileApprovalState.pending_review)

    said = await _agrees(w, share, approved)
    assert said["recipient"] is True
    assert said["reviewer"] is content_review
    assert said["colleague"] is False
