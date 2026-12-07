"""A quarantine ends the share it revoked as that share was, and on time.

B3-01: the flag revokes a share held for approval as it does a live one, and
an admin's release put every share it had revoked back to `active` - so a held
share went out to its recipients, announced, with nobody having approved it,
and an admin could clear their own held share past "no self-approval, ever" by
releasing a flagged file of it. The revoke now records the state it ended,
and a held share comes back held.

B3-04: `terminated_at` is when a share ENDED. A rejection stamps it, and
neither a resubmit nor the approval after it cleared it, while the quarantine
kept a stamp it found - so a flag on a share rejected and approved long ago
handed its clean files to the orphan reclaim that same night, their grace
counted from the old rejection. They could not be brought back.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.file import File, FileApprovalState, FileState
from app.models.notification import Notification, NotificationCategory
from app.models.share import Share, ShareKind, ShareState
from app.models.user import User, UserRole
from app.services import quarantine as q_svc
from app.services import quarantine_admin as qadmin_svc
from app.services import settings as settings_svc
from app.services import share as share_svc
from app.services import share_approval as approval_svc
from app.utils.timeutil import utc_now

PW = "Pass12345678!"
K = settings_svc.Keys


@pytest.fixture
def org(make_user, db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.settings.STORAGE_ROOT", str(tmp_path / "files"))
    monkeypatch.setattr("app.config.settings.QUARANTINE_DIR", str(tmp_path / "quarantine"))
    people = {
        "admin": make_user(email="admin@test.local", role=UserRole.admin, password=PW),
        # An approver who is not an admin.
        "reviewer": make_user(email="reviewer@test.local", role=UserRole.employee),
        "sender": make_user(email="sender@test.local", role=UserRole.employee),
        "recipient": make_user(email="to@test.local", role=UserRole.employee),
    }
    for key, value in (
        (K.SHARE_APPROVAL_ENABLED, "true"),
        (K.SHARE_APPROVAL_APPROVER_MODE, "admins_only"),
        (K.SHARE_APPROVAL_SCOPE, "all"),
        (K.SHARE_APPROVAL_APPROVER_USERS, json.dumps([people["reviewer"].id])),
    ):
        settings_svc.set_value(db, key=key, value=value, actor=None)
    db.commit()
    return people


def _held_share(db, org) -> Share:
    share = share_svc.create_share(
        db,
        created_by=org["sender"],
        kind=ShareKind.outbound,
        recipient_user_ids=[org["recipient"].id],
        expires_at=utc_now() + timedelta(days=30),
        subject="Q3",
    )
    db.commit()
    assert share.state == ShareState.pending_approval
    return share


def _file(db, share: Share, tmp_path, *, state: FileState, approval=FileApprovalState.approved) -> File:
    fid = str(uuid.uuid4())
    on_disk = tmp_path / f"{fid}.bin"
    on_disk.write_bytes(b"EICAR_FAKE")
    f = File(
        id=fid,
        share_id=share.id,
        original_filename=f"{fid[:8]}.bin",
        mime_type="application/octet-stream",
        size_bytes=10,
        state=state,
        approval_state=approval,
        storage_path=str(on_disk),
        uploaded_by_id=share.created_by_id,
    )
    db.add(f)
    db.commit()
    return f


def _approve(db, org, share: Share) -> None:
    db.refresh(share)
    share_svc.approve_share(
        db, user=org["admin"], share=share, expect_fingerprint=approval_svc.content_fingerprint(db, share)
    )
    db.commit()


def _told(db, user: User, category: NotificationCategory) -> list[Notification]:
    return db.query(Notification).filter(Notification.user_id == user.id, Notification.category == category).all()


def _revoke_row(db, share: Share) -> AuditLog:
    return (
        db.query(AuditLog)
        .filter(AuditLog.event_type == AuditEventType.share_revoked.value, AuditLog.target_id == share.id)
        .order_by(AuditLog.id.desc())
        .first()
    )


# --- B3-01 ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_released_file_puts_a_held_share_back_in_the_queue(org, db, client, login_as, tmp_path):
    share = _held_share(db, org)
    flagged = _file(db, share, tmp_path, state=FileState.ready_unscanned)
    assert len(_told(db, org["reviewer"], NotificationCategory.share_pending_approval)) == 1
    q_svc.quarantine_file(db, file=flagged, signature="Eicar-Test-Signature")
    db.commit()
    assert db.get(Share, share.id).state == ShareState.revoked

    token, _ = await login_as("admin@test.local", PW)
    r = await client.post(
        f"/api/admin/files/{flagged.id}/quarantine/release",
        headers={"Authorization": f"Bearer {token}"},
        json={"reason": "manual review found a false positive"},
    )
    assert r.status_code == 204, r.text

    db.expire_all()
    back = db.get(Share, share.id)
    assert back.state == ShareState.pending_approval
    assert (back.approval_decided_by_id, back.approval_decided_at) == (None, None)
    assert back.terminated_at is None
    assert not db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.share_approved.value).count()
    # The approvers are asked again; the recipient hears nothing yet.
    assert len(_told(db, org["reviewer"], NotificationCategory.share_pending_approval)) == 2
    assert _told(db, org["recipient"], NotificationCategory.share_created) == []
    (released,) = _told(db, org["sender"], NotificationCategory.file_quarantine_released)
    assert released.payload_json["share_restored"] is False, "the uploader was told the recipients have it"
    assert _revoke_row(db, share).extra["prior_state"] == "pending_approval"


@pytest.mark.parametrize(("approved", "comes_back"), [(False, ShareState.pending_approval), (True, ShareState.active)])
def test_a_revoke_recorded_before_the_state_was_kept_reads_the_approval(org, db, tmp_path, approved, comes_back):
    """A revoke written by an older release names no state: a share that needed
    approval and was never decided was held, every other share was live."""
    share = _held_share(db, org)
    approval = FileApprovalState.approved
    if approved:
        _approve(db, org, share)
        approval = FileApprovalState.pending_review
    flagged = _file(db, share, tmp_path, state=FileState.ready_unscanned, approval=approval)
    q_svc.quarantine_file(db, file=flagged, signature="Eicar-Test-Signature")
    db.commit()
    row = _revoke_row(db, share)
    assert row.extra["reason"] == "av_quarantine"
    row.extra = {k: v for k, v in row.extra.items() if k != "prior_state"}
    db.commit()

    qadmin_svc.release(db, admin=org["admin"], file=flagged, reason="manual review found a false positive")
    db.commit()
    db.refresh(share)
    assert share.state == comes_back
    assert share.terminated_at is None


# --- B3-04 ------------------------------------------------------------------


def test_a_share_that_leaves_rejected_drops_its_end_time(org, db):
    share = _held_share(db, org)
    share_svc.reject_share(db, user=org["admin"], share=share, reason="not yet")
    db.commit()
    assert share.terminated_at is not None

    share_svc.resubmit_share(db, user=org["sender"], share=share)
    db.commit()
    db.refresh(share)
    assert (share.state, share.terminated_at) == (ShareState.pending_approval, None)

    # What a resubmit before this fix left behind: the approval clears it too.
    share.terminated_at = utc_now() - timedelta(days=10)
    db.commit()
    _approve(db, org, share)
    db.refresh(share)
    assert (share.state, share.terminated_at) == (ShareState.active, None)


def test_a_flag_stamps_its_own_revoke_time(org, db, tmp_path):
    share = _held_share(db, org)
    _approve(db, org, share)
    share.terminated_at = utc_now() - timedelta(days=10)
    db.commit()
    flagged = _file(db, share, tmp_path, state=FileState.ready_unscanned, approval=FileApprovalState.pending_review)

    q_svc.quarantine_file(db, file=flagged, signature="Eicar-Test-Signature")
    db.commit()
    db.refresh(share)
    assert share.state == ShareState.revoked
    assert share.terminated_at > utc_now() - timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_flag_on_a_once_rejected_share_leaves_its_other_files_their_grace(org, db, tmp_path):
    from app.workers.reclaim_orphaned_files import reclaim_orphaned_files

    share = _held_share(db, org)
    sibling = _file(db, share, tmp_path, state=FileState.clean)
    share_svc.reject_share(db, user=org["admin"], share=share, reason="not yet")
    share.terminated_at = utc_now() - timedelta(days=10)  # rejected on day 0
    db.commit()
    share_svc.resubmit_share(db, user=org["sender"], share=share)
    db.commit()
    _approve(db, org, share)
    flagged = _file(db, share, tmp_path, state=FileState.ready_unscanned, approval=FileApprovalState.pending_review)
    q_svc.quarantine_file(db, file=flagged, signature="Eicar-Test-Signature")
    db.commit()

    out = await reclaim_orphaned_files(None)

    assert out["reclaimed"] == 0
    db.refresh(sibling)
    assert sibling.state == FileState.clean
    assert tmp_path.joinpath(f"{sibling.id}.bin").is_file()
