"""A direct upload in flight holds its share's announcement, as a tus upload does.

A tus upload has its `files` row (`uploading`) from /init on, and that row keeps
the announce sweep's "nothing uploading" false. A direct upload had no row until
its whole body had been read - FastAPI parses the multipart form before any
dependency or handler runs - so with a PDF landed and a video still arriving the
sweep saw nothing in flight and 90 s of quiet, told the recipients about the PDF
and never about the video (audit 2026-12, C2-04: the desktop client sends small
files this way, four at a time).

The route now marks the uploader while the body arrives (upload_liveness), and
the sweep waits on that mark. It also commits the row before moving the bytes,
so the hold carries on through the copy.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from app.models.file import File, FileState
from app.models.notification import Notification, NotificationCategory
from app.models.share import ShareKind
from app.models.user import UserRole
from app.services import share as share_svc
from app.services import upload_liveness
from app.utils.timeutil import utc_now

from ._share_helpers import land_file

PW = "Pass12345678!"


@pytest.fixture(autouse=True)
def fake_marks(monkeypatch):
    """upload_liveness's marks in an in-memory Redis (never the live one)."""
    store: dict[str, dict[str, float]] = {}

    class _Fake:
        def zadd(self, key, mapping):
            store.setdefault(key, {}).update(mapping)

        def expire(self, key, _ttl):
            return True

        def zrem(self, key, *members):
            for m in members:
                store.get(key, {}).pop(m, None)

        def zremrangebyscore(self, key, lo, hi):
            d = store.get(key, {})
            for m in [m for m, sc in d.items() if lo <= sc <= hi]:
                d.pop(m)

        def zcard(self, key):
            return len(store.get(key, {}))

    monkeypatch.setattr(upload_liveness, "get_redis", lambda: _Fake())
    return store


def _announced(db, rec) -> int:
    return (
        db.query(Notification)
        .filter(Notification.user_id == rec.id, Notification.category == NotificationCategory.share_created)
        .count()
    )


def _quiet_share_with_one_clean_file(db, make_user):
    sender = make_user(email="emp@test.local", role=UserRole.employee, password=PW)
    rec = make_user(email="rec@test.local", role=UserRole.employee, password=PW)
    share = share_svc.create_share(
        db,
        created_by=sender,
        kind=ShareKind.outbound,
        recipient_user_ids=[rec.id],
        expires_at=utc_now() + timedelta(days=1),
    )
    first = land_file(db, share, sender, name="brief.pdf")
    first.created_at = utc_now() - timedelta(seconds=share_svc.ANNOUNCE_QUIET_SECONDS + 30)
    db.commit()
    return sender, rec, share


@pytest.mark.asyncio
async def test_the_sweep_waits_for_a_direct_upload_whose_body_is_still_arriving(db, make_user, client, login_as):
    sender, rec, share = _quiet_share_with_one_clean_file(db, make_user)
    token, _ = await login_as("emp@test.local", PW)
    boundary = "fhboundary"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="share_id"\r\n\r\n{share.id}\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="video.mp4"\r\n'
        "Content-Type: video/mp4\r\n\r\n"
    ).encode()
    mid_transfer: list[bool] = []

    async def body():
        yield head
        yield b"v" * 4096
        # The video is half-way up. The sweep runs now.
        mid_transfer.append(share_svc.announce_if_ready(db, share.id, require_quiet=True))
        db.commit()
        yield b"v" * 4096
        yield f"\r\n--{boundary}--\r\n".encode()

    resp = await client.post(
        "/api/uploads/direct",
        content=body(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
    )

    assert resp.status_code == 201, resp.text
    assert mid_transfer == [False], "the share was announced with its second file still arriving"
    assert _announced(db, rec) == 0
    db.expire_all()
    assert db.get(File, resp.json()["file_id"]).state == FileState.ready_unscanned
    assert upload_liveness.direct_upload_in_flight(sender.id) is False, "the mark outlived the upload"


@pytest.mark.asyncio
async def test_without_one_the_sweep_announces(db, make_user):
    """The control: the same share, nothing in flight."""
    _sender, rec, share = _quiet_share_with_one_clean_file(db, make_user)

    assert share_svc.announce_if_ready(db, share.id, require_quiet=True) is True
    db.commit()
    assert _announced(db, rec) == 1


def test_a_mark_left_behind_lapses_on_its_own(db, make_user, monkeypatch):
    """A process that dies mid-upload never clears its mark; it must not hold
    the owner's shares beyond DIRECT_MARK_TTL_SEC."""
    sender, _rec, share = _quiet_share_with_one_clean_file(db, make_user)
    upload_liveness.direct_upload_started(sender.id)
    assert share_svc.announce_if_ready(db, share.id, require_quiet=True) is False

    later = time.time() + upload_liveness.DIRECT_MARK_TTL_SEC + 1
    monkeypatch.setattr(upload_liveness.time, "time", lambda: later)
    assert share_svc.announce_if_ready(db, share.id, require_quiet=True) is True


@pytest.mark.asyncio
async def test_the_row_is_committed_before_the_bytes_move(db, make_user, client, login_as, monkeypatch):
    """So the hold carries on through the copy (the `uploading` row), and the
    share's row lock `create_pending` takes is not held across it: four
    parallel uploads to one share queued behind each other's copies."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.routers import uploads as uploads_router
    from app.services import storage_backend as sb

    _sender, _rec, share = _quiet_share_with_one_clean_file(db, make_user)
    token, _ = await login_as("emp@test.local", PW)
    backend = sb.get_storage_backend()
    real_finalize, real_pending, events = backend.finalize, uploads_router.file_svc.create_pending, []

    def _create_pending(*a, **kw):
        events.append("row")
        return real_pending(*a, **kw)

    def _finalize(src, locator):
        events.append("move")
        events.append(share_svc.announce_if_ready(db, share.id, require_quiet=True))
        real_finalize(src, locator)

    def _committed(_session):
        events.append("commit")

    monkeypatch.setattr(uploads_router.file_svc, "create_pending", _create_pending)
    monkeypatch.setattr(backend, "finalize", _finalize)
    event.listen(Session, "after_commit", _committed)
    try:
        resp = await client.post(
            "/api/uploads/direct",
            data={"share_id": share.id},
            files={"file": ("video.mp4", b"v" * 100, "video/mp4")},
            headers={"Authorization": f"Bearer {token}"},
        )
    finally:
        event.remove(Session, "after_commit", _committed)

    assert resp.status_code == 201, resp.text
    between = events[events.index("row") : events.index("move")]
    assert "commit" in between, "the bytes moved with the row (and the share lock) still uncommitted"
    assert events[events.index("move") + 1] is False, "announced while the file was being stored"


@pytest.mark.asyncio
async def test_a_failed_move_ends_the_committed_row(db, make_user, client, login_as, monkeypatch):
    from app.services import storage_backend as sb

    _sender, _rec, share = _quiet_share_with_one_clean_file(db, make_user)
    token, _ = await login_as("emp@test.local", PW)
    backend = sb.get_storage_backend()

    def _boom(src, locator):
        raise OSError("disk full")

    monkeypatch.setattr(backend, "finalize", _boom)

    with pytest.raises(OSError):
        await client.post(
            "/api/uploads/direct",
            data={"share_id": share.id},
            files={"file": ("video.mp4", b"v" * 100, "video/mp4")},
            headers={"Authorization": f"Bearer {token}"},
        )

    db.expire_all()
    left = db.query(File).filter(File.share_id == share.id, File.original_filename == "video.mp4").one()
    assert left.state == FileState.deleted, "a failed upload left an `uploading` row holding the share"
