"""Orphaned-file reclaim: revoke stamps terminated_at; the grace-window cron
frees bytes + quota; admins can reclaim immediately + filter orphans.

An orphan = a file still on disk in state clean/ready_unscanned whose parent
share is revoked, rejected or deleted (bytes still counting quota, invisible in the
active-only Sent/Received view).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import settings as settings_svc


def _now():
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


def _make_share(db, owner_id, *, state=ShareState.revoked, terminated_ago_days=None):
    s = Share(created_by_id=owner_id, kind=ShareKind.outbound, state=state)
    if terminated_ago_days is not None:
        s.terminated_at = _now() - timedelta(days=terminated_ago_days)
    db.add(s)
    db.flush()
    return s


def _make_file(db, share_id, owner_id, *, state=FileState.clean, size=1000, name="f.bin"):
    f = File(
        share_id=share_id,
        original_filename=name,
        mime_type="application/octet-stream",
        size_bytes=size,
        storage_path=f"{os.environ['STORAGE_ROOT']}/does-not-exist.bin",
        state=state,
        uploaded_by_id=owner_id,
    )
    db.add(f)
    db.flush()
    return f


# ---- revoke stamps terminated_at -----------------------------------------


def test_revoke_share_stamps_terminated_at(make_user, db):
    from app.services import share as share_svc

    owner = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=owner,
        kind=ShareKind.outbound,
        recipient_user_ids=[recipient.id],
        expires_at=_now() + timedelta(hours=1),
    )
    db.commit()
    assert share.terminated_at is None
    share_svc.revoke_share(db, user=owner, share=share)
    db.commit()
    db.refresh(share)
    assert share.state == ShareState.revoked
    assert share.terminated_at is not None


# ---- the reclaim cron ------------------------------------------------------


@pytest.mark.asyncio
async def test_cron_reclaims_orphan_past_grace(make_user, db):
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=10)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    res = await reclaim_orphaned_files(None)
    assert res["reclaimed"] == 1
    db.refresh(f)
    assert f.state == FileState.deleted


@pytest.mark.asyncio
async def test_cron_skips_within_grace(make_user, db):
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=1)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    res = await reclaim_orphaned_files(None)
    assert res["reclaimed"] == 0
    db.refresh(f)
    assert f.state == FileState.clean


@pytest.mark.asyncio
async def test_cron_skips_quarantined_and_active(make_user, db):
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    # Quarantined file (infected) under a revoked share - must NOT be swept.
    q_share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=10)
    qf = _make_file(db, q_share.id, owner.id, state=FileState.infected)
    # Active share's clean file - must NOT be swept.
    a_share = _make_share(db, owner.id, state=ShareState.active)
    af = _make_file(db, a_share.id, owner.id, state=FileState.clean)
    db.commit()

    res = await reclaim_orphaned_files(None)
    assert res["reclaimed"] == 0
    db.refresh(qf)
    db.refresh(af)
    assert qf.state == FileState.infected
    assert af.state == FileState.clean


@pytest.mark.asyncio
async def test_cron_disabled_at_zero(make_user, db):
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    settings_svc.set_value(db, key=settings_svc.Keys.ORPHAN_RECLAIM_AFTER_DAYS, value="0", actor=None)
    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=99)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    res = await reclaim_orphaned_files(None)
    assert res.get("disabled") is True
    db.refresh(f)
    assert f.state == FileState.clean


@pytest.mark.asyncio
async def test_cron_stamps_null_terminated_at_and_defers(make_user, db):
    """A terminal share with no terminated_at (e.g. quarantine-revoked sibling)
    gets stamped now() and is NOT reclaimed this round (full grace from now)."""
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked)  # terminated_at None
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    res = await reclaim_orphaned_files(None)
    assert res["reclaimed"] == 0
    db.refresh(share)
    db.refresh(f)
    assert share.terminated_at is not None  # stamped
    assert f.state == FileState.clean  # deferred


# ---- admin reclaim endpoint + orphaned filter -----------------------------


async def _admin_headers(make_user, login_as, email="admin@test.local"):
    make_user(email=email, role=UserRole.admin)
    token, _ = await login_as(email, "TestPassword123!")
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_admin_reclaim_endpoint(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=0)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    r = await client.post(f"/api/admin/files/{f.id}/reclaim", headers=headers)
    assert r.status_code == 204, r.text
    db.refresh(f)
    assert f.state == FileState.deleted


@pytest.mark.asyncio
async def test_admin_reclaim_refuses_active_share_file(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.active)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    r = await client.post(f"/api/admin/files/{f.id}/reclaim", headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "NOT_ORPHANED"


@pytest.mark.asyncio
async def test_admin_reclaim_requires_admin(client, db, make_user, login_as):
    make_user(email="emp@test.local", role=UserRole.employee)
    owner = make_user(email="u@test.local", role=UserRole.client)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=0)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()
    token, _ = await login_as("emp@test.local", "TestPassword123!")
    r = await client.post(
        f"/api/admin/files/{f.id}/reclaim",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_orphaned_filter_and_flag(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    owner = make_user(email="u@test.local", role=UserRole.employee)
    orphan_share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=2)
    orphan_f = _make_file(db, orphan_share.id, owner.id, state=FileState.clean, name="orphan.bin")
    active_share = _make_share(db, owner.id, state=ShareState.active)
    _make_file(db, active_share.id, owner.id, state=FileState.clean, name="active.bin")
    db.commit()

    r = await client.get("/api/admin/files?orphaned=true", headers=headers)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["file_id"] == orphan_f.id
    assert items[0]["is_orphaned"] is True


@pytest.mark.asyncio
async def test_the_cron_does_not_report_bytes_it_could_not_free(make_user, db, monkeypatch):
    """v2.8.0 deferred the byte unlink until after the commit so a multi-GB
    delete could not hold row locks. Right call, but the failure went inside
    out: `purge_locators` swallowed the error while `reclaimed` and
    `bytes_freed` were incremented regardless, so the run reported success and
    emailed every admin "Reclaimed 1 orphaned file(s) (X MB)" for bytes still on
    the volume - and the row was now `deleted`, which is outside this sweeper's
    own filter, so nothing ever retried. v2.7.3 raised here, left the row
    `clean`, and self-healed on the next nightly run (audit #2 cross-check,
    INT-5).
    """
    from app.services import file as file_svc
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.revoked, terminated_ago_days=10)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    def _refuse(_self, _locator):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(type(file_svc.get_storage_backend()), "delete", _refuse, raising=True)

    res = await reclaim_orphaned_files(None)
    assert res["reclaimed"] == 0, "reported freeing bytes that are still on disk"
    assert res["bytes_freed"] == 0
    assert res["failed"] == 1

    from app.models.audit_log import AuditLog

    assert db.query(AuditLog).filter(AuditLog.event_type == "file_purge_failed").count() == 1, (
        "no durable trace of bytes that are still on the volume"
    )

    # Why the record is the only recourse: the row is `deleted` now, and this
    # sweeper only walks clean/ready_unscanned, so it will never see this file
    # again however many times it runs.
    db.refresh(f)
    assert f.state == FileState.deleted
    res2 = await reclaim_orphaned_files(None)
    assert res2["reclaimed"] == 0 and res2["failed"] == 0, (
        "the file is out of the sweeper's reach; nothing will retry it"
    )


# ---- one definition of an orphan (B2-12) -----------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("state", list(ShareState), ids=lambda s: s.value)
async def test_file_history_calls_orphaned_exactly_what_the_cron_reclaims(make_user, db, state):
    """File History kept its own list of terminal share states (revoked,
    deleted) while the cron swept rejected shares too: the badge, the filter and
    the admin's Reclaim (409 NOT_ORPHANED) all disowned files the cron freed
    that night. Every share state, both readers."""
    from app.services import file_admin
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=state, terminated_ago_days=10)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()
    badged = file_admin.is_orphan(f, share)

    await reclaim_orphaned_files(None)
    db.refresh(f)
    assert (f.state == FileState.deleted) is badged


@pytest.mark.asyncio
async def test_an_admin_reclaims_a_rejected_shares_file_from_file_history(client, db, make_user, login_as):
    headers = await _admin_headers(make_user, login_as)
    owner = make_user(email="u@test.local", role=UserRole.employee)
    share = _make_share(db, owner.id, state=ShareState.rejected, terminated_ago_days=0)
    f = _make_file(db, share.id, owner.id, state=FileState.clean)
    db.commit()

    listed = (await client.get("/api/admin/files?orphaned=true", headers=headers)).json()["items"]
    assert [(i["file_id"], i["is_orphaned"]) for i in listed] == [(f.id, True)]
    r = await client.post(f"/api/admin/files/{f.id}/reclaim", headers=headers)
    assert r.status_code == 204, r.text
