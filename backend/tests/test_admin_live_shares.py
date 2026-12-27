"""What a person has sent that is still out, on the admin's page of that person.

Disabling an account ends its sessions and API tokens and leaves its shares and
public links working - on purpose: a client must not lose what they were sent
because someone left. But the admin could not see which of a leaver's shares
were still out or hung on a public link, and had no way to end them in one step
(owner's decision 2026-12-27: keep them live, list them, offer "end all").
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState

from ._visibility_world import ADMIN, CLIENT, EMPLOYEE, World


@pytest.fixture
def world(db, client, monkeypatch, tmp_path) -> World:
    w = World(db, client, monkeypatch, tmp_path)
    w.person("admin", ADMIN)
    w.person("leaver", EMPLOYEE)
    w.person("colleague", EMPLOYEE)
    w.person("client", CLIENT)
    return w


def _left_behind(w: World) -> dict[str, Share]:
    leaver, client = w["leaver"], w["client"]
    out = {
        "plain": w.share(leaver, to=(client,), subject="Offer"),
        "linked": w.share(leaver, to=(client,), subject="Price list"),
        "ended": w.share(leaver, to=(client,), subject="Old", state=ShareState.expired),
        "someone_elses": w.share(w["colleague"], to=(client,), subject="Not theirs"),
        "to_them": w.share(w["colleague"], to=(leaver,), subject="Received by the leaver"),
    }
    w.file(out["plain"], "offer.pdf")
    w.file(out["linked"], "prices.pdf")
    w.file(out["someone_elses"], "other.pdf")
    w.link(out["linked"])
    return out


@pytest.mark.asyncio
async def test_the_admin_sees_what_a_person_still_has_out_and_what_hangs_on_a_link(world):
    w = world
    shares = _left_behind(w)

    r = await w.get("admin", f"/api/admin/users/{w['leaver'].id}/live-shares")

    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["total"], body["with_public_link"]) == (2, 1)
    assert {(i["subject"], i["has_public_link"], i["file_count"]) for i in body["items"]} == {
        ("Offer", False, 1),
        ("Price list", True, 1),
    }
    assert shares["ended"].id not in [i["id"] for i in body["items"]]
    # Switching the account off changes none of it.
    w["leaver"].is_disabled = True
    w.db.commit()
    assert (await w.get("admin", f"/api/admin/users/{w['leaver'].id}/live-shares")).json()["total"] == 2
    assert (await w.get("client", f"/api/shares/{shares['plain'].id}")).status_code == 200


@pytest.mark.asyncio
async def test_end_all_ends_that_persons_shares_and_nobody_elses(world):
    w = world
    shares = _left_behind(w)
    token = None
    for s in (shares["linked"],):
        from app.services import public_link as public_link_svc

        token = public_link_svc.get_active_link_for_share(w.db, s.id)
    assert token is not None

    r = await w.post("admin", f"/api/admin/users/{w['leaver'].id}/end-shares")

    assert r.status_code == 200, r.text
    assert r.json() == {"ended": 2, "failed": 0}
    w.db.expire_all()
    states = {name: w.db.get(Share, s.id).state for name, s in shares.items()}
    assert states == {
        "plain": ShareState.expired,
        "linked": ShareState.expired,
        "ended": ShareState.expired,
        "someone_elses": ShareState.active,
        "to_them": ShareState.active,
    }
    # The files are gone with them, and the client is refused from now on.
    gone = w.db.query(File).filter(File.share_id.in_([shares["plain"].id, shares["linked"].id])).all()
    assert {f.state for f in gone} == {FileState.deleted}
    assert (await w.get("client", f"/api/files/{gone[0].id}/download")).status_code in (403, 404, 410)
    assert (await w.get("admin", f"/api/admin/users/{w['leaver'].id}/live-shares")).json()["total"] == 0
    # One audit row per share, in the admin's name.
    ended = w.db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.share_expired).all()
    assert sorted(a.target_id for a in ended) == sorted([shares["plain"].id, shares["linked"].id])
    assert {a.actor_user_id for a in ended} == {w["admin"].id}
    # Again: nothing left to end.
    assert (await w.post("admin", f"/api/admin/users/{w['leaver'].id}/end-shares")).json() == {"ended": 0, "failed": 0}


@pytest.mark.asyncio
async def test_a_clients_live_uploads_are_listed_the_same_way(world):
    w = world
    upload = w.share(w["client"], kind=ShareKind.inbound, subject="Signed contract")
    w.file(upload)

    body = (await w.get("admin", f"/api/admin/users/{w['client'].id}/live-shares")).json()

    assert [(i["subject"], i["kind"]) for i in body["items"]] == [("Signed contract", "inbound")]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["colleague", "client", "leaver"])
async def test_only_an_admin_lists_and_ends(world, who):
    w = world
    _left_behind(w)
    assert (await w.get(who, f"/api/admin/users/{w['leaver'].id}/live-shares")).status_code == 403
    assert (await w.post(who, f"/api/admin/users/{w['leaver'].id}/end-shares")).status_code == 403
    assert (
        w.db.query(Share).filter(Share.created_by_id == w["leaver"].id, Share.state == ShareState.active).count() == 2
    )
