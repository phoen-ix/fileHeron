"""Files added to an approved share: who is told what, and when (audit 2026-12).

B3-05  A clean file awaiting its own review counted as ready, so a share
       approved before its files landed was announced for files the recipients
       get 409 on, with a `file_count` that included them; and `files-added`
       returned on "announcement still owed" before it pinged the approvers, so
       nobody was asked to decide.
B3-06  Releasing the files mailed the recipients at once: the owner's "notify"
       choice was never stored (only audited), and a file still being scanned
       was announced with a link that answered 425.
B3-07  The release UPDATE was a current read not bound to the files the
       approver's fingerprint covered; approve_share and create_pending read
       the share without a lock.
B3-08  Editing the download limit computed from an unlocked load and handed
       back a download made meanwhile.
Extra  A discard told the owner "Your share was not approved - the files are
       kept, resubmit it", which is the share-level wording and false here.
"""

from __future__ import annotations

import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from app.models.email_log import EmailLog
from app.models.file import File, FileApprovalState, FileState
from app.models.notification import Notification, NotificationCategory
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import file as file_svc
from app.services import settings as settings_svc
from app.services import share as share_svc
from app.services import share_approval as approval_svc
from app.utils.timeutil import utc_now

PW = "Pass12345678!"


def _enable(db):
    k = settings_svc.Keys
    for key, value in (
        (k.SHARE_APPROVAL_ENABLED, "true"),
        (k.SHARE_APPROVAL_APPROVER_MODE, "admins_only"),
        (k.SHARE_APPROVAL_SCOPE, "outbound"),
        (k.SHARE_APPROVAL_EXEMPT_APPROVERS, "true"),
    ):
        settings_svc.set_value(db, key=key, value=value, actor=None)
    db.commit()


def _bytes() -> str:
    p = Path(tempfile.mkdtemp(prefix="fh-added-files-")) / "f.bin"
    p.write_bytes(b"bytes")
    return str(p)


def _seed(db, share, owner, *, state=FileState.clean) -> File:
    f = File(
        id=str(uuid.uuid4()),
        share_id=share.id,
        original_filename="seed.txt",
        mime_type="text/plain",
        size_bytes=5,
        storage_path=_bytes(),
        state=state,
        uploaded_by_id=owner.id,
    )
    db.add(f)
    db.commit()
    return f


def _add(db, share, owner, *, state=FileState.clean, name="added.txt") -> File:
    """An upload into the live share, as /init + the tus hooks leave it."""
    f = file_svc.create_pending(
        db, share=share, uploader=owner, original_filename=name, mime_type="text/plain", size_bytes=5
    )
    f.state = state
    f.storage_path = _bytes()
    db.commit()
    return f


@pytest.fixture
def world(db, make_user):
    _enable(db)
    w = type("W", (), {})()
    w.admin = make_user(email="admin@test.local", role=UserRole.admin, password=PW)
    w.owner = make_user(email="emp@test.local", role=UserRole.employee, password=PW)
    w.rec = make_user(email="rec@test.local", role=UserRole.employee, password=PW)
    w.share = share_svc.create_share(
        db,
        created_by=w.owner,
        kind=ShareKind.outbound,
        recipient_user_ids=[w.rec.id],
        expires_at=utc_now() + timedelta(days=1),
        subject="quarterly numbers",
    )
    db.commit()
    assert w.share.state == ShareState.pending_approval
    return w


def _approve(db, w):
    share_svc.approve_share(
        db, user=w.admin, share=w.share, expect_fingerprint=approval_svc.content_fingerprint(db, w.share)
    )
    db.commit()
    share_svc.notify_after_commit(db, w.share.id)


def _notes(db, user, category) -> list[Notification]:
    return db.query(Notification).filter(Notification.user_id == user.id, Notification.category == category).all()


async def _hdr(login_as, email):
    token, _ = await login_as(email, PW)
    return {"Authorization": f"Bearer {token}"}


async def _files_added(client, login_as, w, files, *, notify):
    resp = await client.post(
        f"/api/shares/{w.share.id}/files-added",
        json={"notify": notify, "file_ids": [f.id for f in files]},
        headers=await _hdr(login_as, "emp@test.local"),
    )
    assert resp.status_code == 200, resp.text


async def _decide(db, client, login_as, w, *, approve, reason=None):
    db.expire_all()
    resp = await client.post(
        f"/api/shares/{w.share.id}/added-files/decide",
        json={
            "approve": approve,
            "content_fingerprint": approval_svc.content_fingerprint(db, db.get(Share, w.share.id)),
            "reason": reason,
        },
        headers=await _hdr(login_as, "admin@test.local"),
    )
    assert resp.status_code == 200, resp.text
    db.expire_all()


# --- B3-06 ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_release_keeps_the_owners_choice_not_to_notify(db, world, client, login_as):
    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    added = _add(db, w.share, w.owner)
    await _files_added(client, login_as, w, [added], notify=False)

    await _decide(db, client, login_as, w, approve=True)

    assert db.get(File, added.id).approval_state == FileApprovalState.approved
    assert _notes(db, w.rec, NotificationCategory.share_files_added) == [], (
        "the owner unticked 'notify recipients' and the release mailed them anyway"
    )


@pytest.mark.asyncio
async def test_a_release_mid_scan_is_announced_once_the_scan_is_done(db, world, client, login_as):
    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    added = _add(db, w.share, w.owner, state=FileState.ready_unscanned)
    await _files_added(client, login_as, w, [added], notify=True)

    await _decide(db, client, login_as, w, approve=True)
    assert _notes(db, w.rec, NotificationCategory.share_files_added) == [], "mailed a link that answers 425"

    db.get(File, added.id).state = FileState.clean
    db.commit()
    share_svc.notify_after_commit(db, w.share.id)

    (note,) = _notes(db, w.rec, NotificationCategory.share_files_added)
    assert note.payload_json["added_count"] == 1
    assert db.get(Share, w.share.id).pending_added_notice is None


@pytest.mark.asyncio
async def test_the_sweep_does_not_deliver_the_notice_before_the_release(db, world, client, login_as):
    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    added = _add(db, w.share, w.owner)
    await _files_added(client, login_as, w, [added], notify=True)

    share_svc.notify_after_commit(db, w.share.id)  # the minute sweep, or another file's scan
    assert _notes(db, w.rec, NotificationCategory.share_files_added) == [], "told about a file still under review"

    await _decide(db, client, login_as, w, approve=True)
    assert len(_notes(db, w.rec, NotificationCategory.share_files_added)) == 1


# --- B3-05 ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_files_added_before_the_announcement_ping_the_approvers_and_are_not_counted(db, world, client, login_as):
    """Approved mid-scan: the share's own announcement is still owed when the
    owner adds a file. The approvers must be asked, and the announcement must
    count only what the recipients can open."""
    w = world
    seed = _seed(db, w.share, w.owner, state=FileState.ready_unscanned)
    _approve(db, w)
    pings_before = len(_notes(db, w.admin, NotificationCategory.share_pending_approval))
    added = _add(db, w.share, w.owner)

    await _files_added(client, login_as, w, [added], notify=True)

    assert len(_notes(db, w.admin, NotificationCategory.share_pending_approval)) == pings_before + 1, (
        "nobody was asked to decide on the added file"
    )
    db.expire_all()
    db.get(File, seed.id).state = FileState.clean
    db.commit()
    share_svc.notify_after_commit(db, w.share.id)
    (created,) = _notes(db, w.rec, NotificationCategory.share_created)
    assert created.payload_json["file_count"] == 1, "counted a file the recipient gets 409 on"

    await _decide(db, client, login_as, w, approve=True)
    (added_note,) = _notes(db, w.rec, NotificationCategory.share_files_added)
    assert added_note.payload_json["added_count"] == 1


@pytest.mark.asyncio
async def test_a_share_approved_empty_waits_for_the_release(db, world, client, login_as):
    w = world
    _approve(db, w)
    added = _add(db, w.share, w.owner)
    await _files_added(client, login_as, w, [added], notify=False)
    share_svc.notify_after_commit(db, w.share.id)

    assert _notes(db, w.rec, NotificationCategory.share_created) == [], (
        "announced a share whose only file the recipient cannot open"
    )

    await _decide(db, client, login_as, w, approve=True)

    (created,) = _notes(db, w.rec, NotificationCategory.share_created)
    assert created.payload_json["file_count"] == 1
    assert _notes(db, w.rec, NotificationCategory.share_files_added) == []


# --- the discard mail ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_discard_tells_the_owner_in_its_own_words(db, world, client, login_as):
    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    added = _add(db, w.share, w.owner)
    await _files_added(client, login_as, w, [added], notify=True)

    await _decide(db, client, login_as, w, approve=False, reason="Wrong customer")

    assert db.get(File, added.id).state == FileState.deleted
    assert db.get(Share, w.share.id).state == ShareState.active
    assert db.get(Share, w.share.id).pending_added_notice is None, "the discarded files' notice stayed owed"
    mail = (
        db.query(EmailLog)
        .filter(
            EmailLog.recipient_email == "emp@test.local",
            EmailLog.category == NotificationCategory.share_rejected.value,
        )
        .one()
    )
    assert (mail.category, mail.template_slug, mail.subject) == (
        NotificationCategory.share_rejected.value,
        share_svc.ADDED_FILES_DISCARDED_SLUG,
        "Files you added to a share were not approved",
    )
    assert "were not approved and have been removed" in mail.body_text
    assert "Reason: Wrong customer" in mail.body_text
    assert "The rest of the share is unchanged" in mail.body_text
    assert "resubmit" not in mail.body_text and "resubmit" not in mail.body_html
    (bell,) = _notes(db, w.owner, NotificationCategory.share_rejected)
    assert bell.payload_json["outcome"] == share_svc.ADDED_FILES_DISCARDED_OUTCOME
    assert _notes(db, w.rec, NotificationCategory.share_files_added) == []


def test_the_discard_mail_reads_right_in_german(db, world):
    from app.services import email as email_svc

    subject, text, html = email_svc.render_email(
        "de",
        share_svc.ADDED_FILES_DISCARDED_SLUG,
        {"recipient_name": "Eva", "subject": "Q3", "reason": "Falscher Kunde", "share_url": "https://x/share/1"},
    )
    assert subject == "Hinzugefügte Dateien wurden nicht genehmigt"
    assert "nicht genehmigt und entfernt" in text and "Falscher Kunde" in text
    assert "erneut einreichen" not in text + html


# --- B3-07 ------------------------------------------------------------------


def test_a_release_covers_only_the_files_that_were_reviewed(db, world, monkeypatch):
    """The owner's next upload is created between the approver's read of the
    pending files and the UPDATE that releases them."""
    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    reviewed = _add(db, w.share, w.owner)
    fingerprint = approval_svc.content_fingerprint(db, w.share)
    real, late = approval_svc.content_fingerprint, []

    def _owner_uploads_meanwhile(session, share):
        late.append(_add(db, w.share, w.owner, state=FileState.uploading, name="late.bin"))
        return fingerprint

    monkeypatch.setattr(approval_svc, "content_fingerprint", _owner_uploads_meanwhile)
    share_svc.decide_added_files(db, user=w.admin, share=w.share, approve=True, expect_fingerprint=fingerprint)
    db.commit()
    monkeypatch.setattr(approval_svc, "content_fingerprint", real)

    db.expire_all()
    assert db.get(File, reviewed.id).approval_state == FileApprovalState.approved
    assert db.get(File, late[0].id).approval_state == FileApprovalState.pending_review, (
        "released a file nobody reviewed, still uploading"
    )


def _share_locks(db):
    """ORM statements that lock a `shares` row, in order, interleaved with the
    first statement that touches `files` (SQLite compiles FOR UPDATE away, so
    this reads the ORM's own lock request; test_mariadb_row_locks is the
    live-database counterpart)."""
    from sqlalchemy import event

    seen: list[str] = []

    def _record(state):
        stmt = state.statement
        tables = {t.name for t in getattr(stmt, "get_final_froms", lambda: [])()} or {
            getattr(getattr(stmt, "table", None), "name", "")
        }
        if "shares" in tables and getattr(stmt, "_for_update_arg", None) is not None:
            seen.append("lock shares")
        elif "files" in tables:
            seen.append("files")

    event.listen(db, "do_orm_execute", _record)
    return seen, lambda: event.remove(db, "do_orm_execute", _record)


def test_approve_share_locks_the_share_before_reading_its_files(db, world):
    w = world
    _seed(db, w.share, w.owner)
    fingerprint = approval_svc.content_fingerprint(db, w.share)
    seen, stop = _share_locks(db)
    try:
        share_svc.approve_share(db, user=w.admin, share=w.share, expect_fingerprint=fingerprint)
    finally:
        stop()
    assert seen and seen[0] == "lock shares", seen


def test_create_pending_reads_the_share_under_its_lock(db, world):
    w = world
    _approve(db, w)
    seen, stop = _share_locks(db)
    try:
        f = file_svc.create_pending(
            db, share=w.share, uploader=w.owner, original_filename="x.txt", mime_type="text/plain", size_bytes=1
        )
    finally:
        stop()
    assert seen[:1] == ["lock shares"], seen
    assert f.approval_state == FileApprovalState.pending_review


# --- B3-08 ------------------------------------------------------------------


def test_raising_the_limit_does_not_give_back_a_download_made_meanwhile(db, world, session_factory):
    from sqlalchemy import update

    w = world
    _seed(db, w.share, w.owner)
    _approve(db, w)
    share = db.get(Share, w.share.id)
    share.download_limit, share.downloads_remaining = 5, 1
    db.commit()
    assert share.downloads_remaining == 1  # the PATCH's load

    other = session_factory()
    try:  # a recipient's download takes the last unit
        other.execute(
            update(Share)
            .where(Share.id == share.id, Share.downloads_remaining > 0)
            .values(downloads_remaining=Share.downloads_remaining - 1)
        )
        other.commit()
    finally:
        other.close()

    share_svc.update_share_limit(db, user=w.owner, share=share, new_limit=6, clear=False)
    db.commit()

    db.expire_all()
    assert db.get(Share, share.id).downloads_remaining == 1, "5 used of 6 leaves 1, not 2"
