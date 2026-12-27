"""A client's notification settings list only what can reach a client.

Promotion analysis F-022: a client who came to change a password read past a
table of twelve events, among them ones that can never reach them. Asked at the
route, beside an employee, who keeps them all.
"""

from __future__ import annotations

import pytest

from app.services import settings as settings_svc

from ._visibility_world import CLIENT, EMPLOYEE, World

K = settings_svc.Keys


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    w = World(db, client, monkeypatch, tmp_path)
    w.person("employee", EMPLOYEE)
    w.person("client", CLIENT)
    return w


async def _rows(w: World, who: str) -> set[str]:
    r = await w.get(who, "/api/notifications/preferences")
    assert r.status_code == 200, r.text
    return {p["category"] for p in r.json()["items"]}


_NEVER_A_CLIENT = {"account_created", "share_pending_approval"}
_ONLY_WITH_APPROVAL = {"share_approved", "share_rejected"}


@pytest.mark.asyncio
async def test_a_client_is_not_offered_rows_for_what_can_never_reach_them(world):
    w = world
    w.setting(K.PUBLIC_LINK_POLICY_MODE, "employees_admins")

    theirs, staff = await _rows(w, "client"), await _rows(w, "employee")

    assert not theirs & (_NEVER_A_CLIENT | _ONLY_WITH_APPROVAL | {"public_link_downloaded"})
    assert {"share_created", "share_expiring", "login_alert"} <= theirs
    assert (_ONLY_WITH_APPROVAL | {"account_created", "public_link_downloaded", "share_pending_approval"}) <= staff


@pytest.mark.asyncio
async def test_the_rows_come_back_where_the_admin_made_them_possible(world):
    w = world
    w.setting(K.SHARE_APPROVAL_ENABLED, "true")
    w.setting(K.PUBLIC_LINK_POLICY_MODE, "everyone")

    theirs = await _rows(w, "client")

    assert (_ONLY_WITH_APPROVAL | {"public_link_downloaded"}) <= theirs
    assert not theirs & _NEVER_A_CLIENT


@pytest.mark.asyncio
async def test_a_hidden_row_cannot_be_saved_either(world):
    w = world
    r = await w.http.put(
        "/api/notifications/preferences",
        json={"preferences": {"account_created": "off"}},
        headers=w.as_("client"),
    )
    assert r.status_code == 400, r.text
