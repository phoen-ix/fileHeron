"""How long the company keeps what a client sends, and who may move that.

The upload form asked a client the questions it asks an employee: an expiry
(preset to 7 days) and a download limit. So the client decided how long the
company could get at the files - gone after a week whether or not anyone had
fetched them - and a limit of 1 let the first employee in and locked out the
rest. It is the admin's setting now (`sharing.client_upload_retention_days`,
30 days, 0 = until someone ends it), a client is not asked and cannot move it,
and every employee can keep one upload longer or end it (owner's decisions,
2026-12-27). Asked at the routes, with whoever is refused beside whoever is
allowed.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.share import Share, ShareKind
from app.services import settings as settings_svc
from app.services import share as share_svc
from app.utils.timeutil import utc_now

from ._share_helpers import land_file_and_announce
from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World

K = settings_svc.Keys


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    w = World(db, client, monkeypatch, tmp_path)
    w.person("admin", ADMIN)
    w.person("employee", EMPLOYEE)
    w.person("colleague", EMPLOYEE)
    w.person("client", CLIENT)
    w.person("other_client", CLIENT)
    return w


async def _upload_as_client(w: World, **asked) -> Share:
    """What the web app and the desktop client send; `asked` is what an older
    one still adds to it."""
    r = await w.post(
        "client",
        "/api/shares",
        json={"kind": "inbound", "recipients": {"user_ids": [], "group_ids": []}, "expires_at": None, **asked},
    )
    assert r.status_code == 201, r.text
    return w.db.get(Share, r.json()["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "kept_for"),
    [(None, timedelta(days=30)), ("7", timedelta(days=7)), ("0", None)],
)
async def test_a_clients_upload_is_kept_for_the_admins_period_whatever_the_client_asks(world, setting, kept_for):
    w = world
    if setting is not None:
        w.setting(K.CLIENT_UPLOAD_RETENTION_DAYS, setting)
    asked = {"expires_at": (utc_now() + timedelta(hours=1)).isoformat(), "download_limit": 1}

    share = await _upload_as_client(w, **asked)

    assert share.kind == ShareKind.inbound
    assert (share.download_limit, share.downloads_remaining) == (None, None)
    # The clock starts when the files are ready, as for any preset.
    assert share.expires_at is None
    assert share.expires_in_sec == (kept_for.total_seconds() if kept_for else None)
    land_file_and_announce(w.db, share, w["client"])
    w.db.commit()
    w.db.refresh(share)
    if kept_for is None:
        assert share.expires_at is None
    else:
        assert abs(share.expires_at - (utc_now() + kept_for)) < timedelta(minutes=1)


@pytest.mark.asyncio
async def test_staff_keep_their_own_choice_of_expiry_and_limit(world):
    w = world
    until = utc_now() + timedelta(hours=3)
    r = await w.post(
        "employee",
        "/api/shares",
        json={
            "kind": "outbound",
            "recipients": {"user_ids": [w["client"].id], "group_ids": []},
            "expires_at": until.isoformat(),
            "download_limit": 4,
        },
    )
    assert r.status_code == 201, r.text
    share = w.db.get(Share, r.json()["id"])
    assert abs(share.expires_at - until) < timedelta(seconds=2)
    assert share.download_limit == 4


async def _answers(w: World, share: Share, who: str) -> dict:
    """What `who` is told and allowed: the two flags on the share's page, and
    the status of each change tried in turn (expiry, limit)."""
    page = await w.get(who, f"/api/shares/{share.id}")
    told = (
        (page.json()["viewer_can_change_lifetime"], page.json()["viewer_can_end"])
        if page.status_code == 200
        else page.status_code
    )
    later = (utc_now() + timedelta(days=90)).isoformat()
    expiry = await w.http.patch(f"/api/shares/{share.id}", json={"expires_at": later}, headers=w.as_(who))
    limit = await w.http.patch(f"/api/shares/{share.id}", json={"download_limit": 9}, headers=w.as_(who))
    return {"told": told, "expiry": expiry.status_code, "limit": limit.status_code}


@pytest.mark.asyncio
async def test_a_clients_upload_is_extended_by_staff_and_not_by_the_client(world):
    w = world
    share = w.share(w["client"], kind=ShareKind.inbound)
    w.file(share)

    may = {"told": (True, True), "expiry": 200, "limit": 200}
    assert {who: await _answers(w, share, who) for who in ("admin", "employee", "colleague")} == dict.fromkeys(
        ("admin", "employee", "colleague"), may
    )
    # Its sender sees it and may withdraw it, and moves neither date nor limit.
    assert await _answers(w, share, "client") == {"told": (False, True), "expiry": 403, "limit": 403}
    assert await _answers(w, share, "other_client") == {"told": 403, "expiry": 403, "limit": 403}


@pytest.mark.asyncio
async def test_what_staff_sent_stays_its_senders_and_the_admins(world):
    w = world
    share = w.share(w["employee"], to=(w["client"],))
    w.file(share)

    may = {"told": (True, True), "expiry": 200, "limit": 200}
    assert await _answers(w, share, "employee") == may
    assert await _answers(w, share, "admin") == may
    # A colleague is no recipient: not even the page. The recipient reads it.
    assert await _answers(w, share, "colleague") == {"told": 403, "expiry": 403, "limit": 403}
    assert await _answers(w, share, "client") == {"told": (False, False), "expiry": 403, "limit": 403}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("who", "status"),
    [("client", 200), ("employee", 200), ("admin", 200), ("other_client", 403)],
)
@pytest.mark.parametrize("way", ["expire", "revoke"])
async def test_a_clients_upload_is_ended_by_its_sender_and_by_staff(world, who, status, way):
    w = world
    share = w.share(w["client"], kind=ShareKind.inbound)
    w.file(share)

    if way == "expire":
        r = await w.post(who, f"/api/shares/{share.id}/expire")
    else:
        r = await w.http.delete(f"/api/shares/{share.id}", headers=w.as_(who))

    assert r.status_code in ((status, 204) if status == 200 else (status,)), r.text


@pytest.mark.asyncio
async def test_a_colleague_cannot_end_what_another_employee_sent(world):
    w = world
    share = w.share(w["employee"], to=(w["client"],))
    assert (await w.post("colleague", f"/api/shares/{share.id}/expire")).status_code == 403
    assert (await w.post("client", f"/api/shares/{share.id}/expire")).status_code == 403
    assert (await w.post("employee", f"/api/shares/{share.id}/expire")).status_code == 200


@pytest.mark.asyncio
async def test_the_upload_form_is_told_the_period(world):
    w = world
    assert (await w.get("client", "/api/account/me")).json()["client_upload_retention_days"] == 30
    w.setting(K.CLIENT_UPLOAD_RETENTION_DAYS, "0")
    assert (await w.get("client", "/api/account/me")).json()["client_upload_retention_days"] == 0
    assert share_svc.client_upload_lifetime_sec(w.db) is None
