"""Two places where the approval workflow told the user to do the impossible.

flow-approval-9  `create_pending` attaches an upload to a pending share on
                 purpose - the owner keeps assembling while it waits for
                 review. But `register_files_added`, the batch-complete signal,
                 refused any share that was not `active`. So the files were
                 already on the share and the caller was told the batch had
                 failed: the SPA showed an error, the owner re-uploaded, and
                 the bytes and quota charge doubled, with no share-level audit
                 row for either attempt.

flow-approval-6  `approve_share` refuses a share whose expiry has already
                 passed and told the approver to ask the sender to resubmit.
                 `update_share_expiry` then refused the sender, because the
                 share is not `active`. The instruction and the code
                 contradicted each other and the only way out was to discard
                 the share and rebuild it.

From the 2026-07-30 audit.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.middleware.errors import AppError
from app.models.file import File, FileState
from app.models.notification import Notification
from app.models.share import Share, ShareKind, ShareState
from app.models.share_recipient import ShareRecipient
from app.models.user import UserRole
from app.services import share as share_svc
from app.services import share_approval as approval_svc
from app.utils.timeutil import utc_now


@pytest.fixture
def pending(db, make_user):
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    sh = Share(
        created_by_id=owner.id,
        kind=ShareKind.outbound,
        state=ShareState.pending_approval,
        expires_at=utc_now() + timedelta(days=1),
    )
    db.add(sh)
    db.commit()
    return sh, owner


# --- flow-approval-9 --------------------------------------------------------


def test_the_batch_signal_is_accepted_on_a_pending_share(db, pending):
    sh, owner = pending
    share_svc.register_files_added(db, user=owner, share=sh, file_ids=[], notify=False)
    db.commit()


def test_a_terminal_share_is_still_refused(db, make_user):
    """Control: this must not become a way to mutate a revoked share."""
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    sh = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.revoked)
    db.add(sh)
    db.commit()
    with pytest.raises(AppError) as exc:
        share_svc.register_files_added(db, user=owner, share=sh, file_ids=[], notify=False)
    assert exc.value.code == "SHARE_NOT_ACTIVE"


def _with_a_recipient_and_a_file(db, make_user, sh, owner):
    recipient = make_user(email="recipient@test.local", role=UserRole.client)
    db.add(ShareRecipient(share_id=sh.id, recipient_user_id=recipient.id))
    f = File(
        share_id=sh.id,
        original_filename="added.pdf",
        mime_type="application/pdf",
        size_bytes=10,
        uploaded_by_id=owner.id,
        state=FileState.clean,
        storage_path="/nope/added.pdf",
    )
    db.add(f)
    db.commit()
    return recipient, f


def test_recipients_are_not_notified_about_a_share_they_cannot_see(db, make_user, pending):
    """A pending share is invisible to its recipients. Telling them files were
    added both confuses them and discloses that the share exists. (This read
    the function's source for one comparison; it now asks for the notice.)"""
    sh, owner = pending
    recipient, f = _with_a_recipient_and_a_file(db, make_user, sh, owner)
    share_svc.register_files_added(db, user=owner, share=sh, file_ids=[f.id], notify=True)
    db.commit()
    assert db.query(Notification).filter(Notification.user_id == recipient.id).count() == 0


def test_the_same_call_on_a_live_share_does_tell_them(db, make_user, pending):
    """Control: without it the test above passes for a call that tells nobody."""
    sh, owner = pending
    sh.state = ShareState.active
    recipient, f = _with_a_recipient_and_a_file(db, make_user, sh, owner)
    share_svc.register_files_added(db, user=owner, share=sh, file_ids=[f.id], notify=True)
    db.commit()
    assert db.query(Notification).filter(Notification.user_id == recipient.id).count() == 1


# --- flow-approval-6 --------------------------------------------------------


def test_the_sender_can_extend_a_pending_share(db, pending):
    """This is what the approval error instructs them to do."""
    sh, owner = pending
    share_svc.update_share_expiry(db, user=owner, share=sh, new_expires_at=utc_now() + timedelta(days=7))
    db.commit()
    assert sh.expires_at > utc_now()


def test_following_the_approval_error_leads_to_an_approved_share(db, make_user, pending):
    """The defect was not either message alone - it was that following one hit
    the other: approval said "ask the sender to extend it" and extending
    refused a pending share. (This read both functions' source; it now walks
    the path.)"""
    sh, owner = pending
    approver = make_user(email="approver@test.local", role=UserRole.admin)
    sh.expires_at = utc_now() - timedelta(hours=1)
    db.commit()
    reviewed = approval_svc.content_fingerprint(db, sh)

    with pytest.raises(AppError) as exc:
        share_svc.approve_share(db, user=approver, share=sh, expect_fingerprint=reviewed)
    assert exc.value.code == "SHARE_EXPIRY_PASSED"
    assert "ask the sender to extend it" in exc.value.message
    db.rollback()

    share_svc.update_share_expiry(db, user=owner, share=sh, new_expires_at=utc_now() + timedelta(days=7))
    db.commit()
    share_svc.approve_share(db, user=approver, share=sh, expect_fingerprint=approval_svc.content_fingerprint(db, sh))
    db.commit()
    assert sh.state == ShareState.active


def test_a_revoked_share_still_cannot_be_extended(db, make_user):
    """Control: the reason the guard exists is that the bytes may be gone."""
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    sh = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.revoked)
    db.add(sh)
    db.commit()
    with pytest.raises(AppError) as exc:
        share_svc.update_share_expiry(db, user=owner, share=sh, new_expires_at=utc_now() + timedelta(days=1))
    assert exc.value.code == "SHARE_NOT_ACTIVE"
