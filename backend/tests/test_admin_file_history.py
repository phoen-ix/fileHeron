"""Admin file history endpoint (post-Phase 10)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.download_log import DownloadLog, DownloadVia
from app.models.file import File, FileState
from app.models.share import ShareKind, ShareState
from app.models.user import UserRole
from app.services import share as share_svc


def _future(days: int = 7) -> datetime:
    return datetime.now(tz=timezone.utc).replace(tzinfo=None) + timedelta(days=days)


def _make_file(
    db,
    *,
    share,
    uploader,
    name: str = "f.bin",
    size: int = 1024,
    state: FileState = FileState.clean,
) -> File:
    f = File(
        share_id=share.id,
        original_filename=name,
        mime_type="application/octet-stream",
        size_bytes=size,
        uploaded_by_id=uploader.id,
        state=state,
    )
    db.add(f)
    db.commit()
    db.refresh(f)
    return f


@pytest.mark.asyncio
async def test_admin_can_list_files(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="Q3 Reports",
        message=None,
    )
    f = _make_file(db, share=share, uploader=admin, name="report.pdf", size=4096)
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["file_id"] == f.id
    assert item["filename"] == "report.pdf"
    assert item["size_bytes"] == 4096
    assert item["share_subject"] == "Q3 Reports"
    assert item["uploader"]["id"] == admin.id
    assert item["download_count"] == 0
    assert item["last_downloaded_at"] is None
    # The facts, for the page to word in its reader's language - the line the
    # server words itself is English and names the role by its code.
    assert item["recipients"] == {"user_name": rec.display_name, "user_role": "client", "group_name": None, "more": 0}
    assert item["recipients_summary"] == f"{rec.display_name} (client)"


@pytest.mark.asyncio
async def test_admin_files_aggregates_download_log(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="anything",
        message=None,
    )
    f = _make_file(db, share=share, uploader=admin)

    base = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    for i in range(3):
        db.add(
            DownloadLog(
                file_id=f.id,
                share_id=share.id,
                accessed_by_user_id=rec.id,
                accessed_at=base - timedelta(hours=i),
                bytes_served=1024,
                via=DownloadVia.auth,
            )
        )
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["download_count"] == 3
    assert item["last_downloaded_at"] is not None


@pytest.mark.asyncio
async def test_admin_files_includes_deleted(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="gone",
        message=None,
    )
    share.state = ShareState.expired
    _make_file(db, share=share, uploader=admin, state=FileState.deleted)
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files?state=deleted",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["state"] == "deleted"
    assert body["items"][0]["share_state"] == "expired"


@pytest.mark.asyncio
async def test_admin_files_filter_by_uploader(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    other = make_user(email="other@test.local", role=UserRole.employee)
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="x",
        message=None,
    )
    _make_file(db, share=share, uploader=admin, name="admin-file.bin")
    _make_file(db, share=share, uploader=other, name="other-file.bin")
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        f"/api/admin/files?uploader_id={other.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["uploader"]["id"] == other.id


@pytest.mark.asyncio
async def test_admin_files_search_q(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="x",
        message=None,
    )
    _make_file(db, share=share, uploader=admin, name="quarterly-report.pdf")
    _make_file(db, share=share, uploader=admin, name="logs.tar.gz")
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files?q=quarter",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert "quarterly" in body["items"][0]["filename"]


@pytest.mark.asyncio
async def test_admin_files_default_hides_deleted_and_abandoned(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    live = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="live",
        message=None,
    )
    _make_file(db, share=live, uploader=admin, name="live.bin")
    # A deleted file (still on an active share).
    _make_file(db, share=live, uploader=admin, name="gone.bin", state=FileState.deleted)
    # An abandoned upload: file on a failed share.
    failed = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="failed",
        message=None,
    )
    failed.state = ShareState.failed
    _make_file(db, share=failed, uploader=admin, name="abandoned.bin")
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    h = {"Authorization": f"Bearer {token}"}

    # Default: only the live file.
    body = (await client.get("/api/admin/files", headers=h)).json()
    assert [i["filename"] for i in body["items"]] == ["live.bin"]

    # include_inactive: all three.
    body = (await client.get("/api/admin/files?include_inactive=true", headers=h)).json()
    assert body["total"] == 3

    # Explicit state=deleted still surfaces the deleted one despite default-hide.
    body = (await client.get("/api/admin/files?state=deleted", headers=h)).json()
    assert [i["filename"] for i in body["items"]] == ["gone.bin"]


@pytest.mark.asyncio
async def test_admin_delete_file(make_user, db, client, login_as):
    from app.models.audit_log import AuditEventType, AuditLog

    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="x",
        message=None,
    )
    f = _make_file(db, share=share, uploader=rec, name="del.bin")
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    h = {"Authorization": f"Bearer {token}"}

    resp = await client.delete(f"/api/admin/files/{f.id}", headers=h)
    assert resp.status_code == 204
    db.refresh(f)
    assert f.state == FileState.deleted
    # Audit records the ADMIN as actor (not the uploader) with reason.
    audit = (
        db.query(AuditLog)
        .filter(AuditLog.event_type == AuditEventType.file_deleted.value, AuditLog.target_id == f.id)
        .one()
    )
    assert audit.actor_user_id == admin.id
    assert audit.extra["reason"] == "admin_delete"
    # Last live file → parent share auto-revoked.
    db.refresh(share)
    assert share.state == ShareState.revoked

    # Idempotent on already-deleted.
    assert (await client.delete(f"/api/admin/files/{f.id}", headers=h)).status_code == 204
    # Unknown → 404.
    assert (await client.delete("/api/admin/files/nope", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_admin_delete_file_non_admin_forbidden(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    client_u = make_user(email="c@test.local", role=UserRole.client, password="Pass12345678!")
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[client_u.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="x",
        message=None,
    )
    f = _make_file(db, share=share, uploader=admin, name="x.bin")
    db.commit()
    token, _ = await login_as("c@test.local", "Pass12345678!")
    resp = await client.delete(f"/api/admin/files/{f.id}", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_admin_files_admin_only(make_user, client, login_as):
    make_user(email="c@test.local", role=UserRole.client, password="Pass12345678!")
    token, _ = await login_as("c@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_admin_files_pagination(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="x",
        message=None,
    )
    for i in range(5):
        _make_file(db, share=share, uploader=admin, name=f"f-{i}.bin")
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    r1 = await client.get(
        "/api/admin/files?page_size=2&page=1",
        headers={"Authorization": f"Bearer {token}"},
    )
    r3 = await client.get(
        "/api/admin/files?page_size=2&page=3",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r1.status_code == 200
    assert r1.json()["total"] == 5
    assert len(r1.json()["items"]) == 2
    assert len(r3.json()["items"]) == 1


@pytest.mark.asyncio
async def test_from_and_to_with_an_offset_are_read_as_utc(make_user, db, client, login_as):
    """The column is naive UTC. An aware bound reached the comparison as its
    wall-clock fields, so `from=00:00+01:00` filtered from 00:00 UTC, an hour
    late, and missed the upload at 23:30 UTC the day before (audit B8-06)."""
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    rec = make_user(email="r@test.local", role=UserRole.client)
    share = share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        recipient_group_ids=[],
        expires_at=_future(),
        subject="s",
        message=None,
    )
    f = _make_file(db, share=share, uploader=admin, name="late.pdf")
    f.created_at = datetime(2026, 11, 30, 23, 30)
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get(
        "/api/admin/files",
        params={"from": "2026-12-01T00:00:00+01:00", "to": "2026-12-01T23:59:59+01:00"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200, resp.text
    assert [i["file_id"] for i in resp.json()["items"]] == [f.id]
