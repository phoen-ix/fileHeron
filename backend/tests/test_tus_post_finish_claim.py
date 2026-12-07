"""Two post-finish hooks for ONE file row: only the first one finalizes.

Pre-create stays idempotent on purpose (accepted residual #1: @uppy/tus replays
a creation POST whose response was lost), so one envelope can open two tus
uploads. post-finish gated on a plain read of `state == uploading`, and the
state only flips after the bytes have moved - so a second upload finishing
while the first one's copy was still running passed the same check, wrote the
same locator (one per file and month) and moved ITS bytes there. The scan
queued for the file then covered bytes it never read (audit 2026-12-06, B2-02).

The claim belongs to the UPLOAD that won it, so tusd's retry of that same
upload's post-finish - after the claim was committed and the move then failed
(an object-store error, a failed copy) - finishes the file instead of being
turned away as "another upload", which left it `uploading` while the client had
seen success. And no other upload's pre-finish may restamp a claimed row.
"""

from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

import pytest

from app.config import settings
from app.middleware.errors import AppError
from app.models.audit_log import AuditEventType, AuditLog
from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import job_queue, tus_hooks
from app.services import storage_backend as sb
from app.services import tus_signing as ts
from app.utils.timeutil import utc_now

_FILE_ID = "00000000-0000-0000-0000-0000000000b2"


def _post_finish(owner_id: int, share_id: str, upload_id: str, size: int, hook: str = "post-finish") -> dict:
    payload_b64, sig = ts.sign_envelope(
        {
            "v": 1,
            "share_id": share_id,
            "file_id": _FILE_ID,
            "owner_user_id": owner_id,
            "filename": "a.bin",
            "mime_type": "application/octet-stream",
            "max_size": size,
            "exp": int(time.time()) + 600,
        }
    )
    upload = {"ID": upload_id, "Size": size, "MetaData": {"fh_payload": payload_b64, "fh_sig": sig}}
    return {"Type": hook, "Event": {"Upload": upload}}


def test_an_upload_finishing_while_another_finalizes_the_same_file_moves_nothing(
    make_user, db, session_factory, monkeypatch, tmp_path
):
    tus_dir = tmp_path / "tus"
    tus_dir.mkdir()
    monkeypatch.setattr(settings, "TUS_UPLOAD_DIR", str(tus_dir))
    monkeypatch.setattr(settings, "STORAGE_ROOT", str(tmp_path / "files"))
    owner = make_user(email="up@test.local", role=UserRole.employee)
    share = Share(
        created_by_id=owner.id,
        kind=ShareKind.outbound,
        state=ShareState.active,
        expires_at=utc_now() + timedelta(days=1),
    )
    db.add(share)
    db.flush()
    db.add(
        File(
            id=_FILE_ID,
            share_id=share.id,
            original_filename="a.bin",
            mime_type="application/octet-stream",
            size_bytes=4,
            state=FileState.uploading,
            uploaded_by_id=owner.id,
        )
    )
    db.commit()
    (tus_dir / "uploadA").write_bytes(b"GOOD")
    (tus_dir / "uploadB").write_bytes(b"EVIL")

    scans: list[tuple] = []
    monkeypatch.setattr(job_queue, "enqueue", lambda name, *args, **_kw: scans.append((name, *args)))

    backend = sb.get_storage_backend()
    real_finalize = backend.finalize

    def b_finishes_during_as_copy(src: str, locator: str) -> None:
        # B's last PATCH lands while A's bytes are still being copied; tusd
        # calls B's hook in a request of its own.
        monkeypatch.setattr(backend, "finalize", real_finalize)
        other = session_factory()
        try:
            tus_hooks.handle_post_finish(other, _post_finish(owner.id, share.id, "uploadB", 4))
        finally:
            other.close()
        real_finalize(src, locator)

    monkeypatch.setattr(backend, "finalize", b_finishes_during_as_copy)

    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))

    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert row.state == FileState.ready_unscanned
    assert Path(row.storage_path).read_bytes() == b"GOOD"
    assert (tus_dir / "uploadB").read_bytes() == b"EVIL", "the second upload's bytes went to the claimed locator"
    assert scans == [("av_scan_file", _FILE_ID)]
    finalized = db.query(AuditLog).filter(
        AuditLog.event_type == AuditEventType.file_finalized.value, AuditLog.target_id == _FILE_ID
    )
    assert finalized.count() == 1


def test_a_finalized_file_is_not_finalized_again(make_user, db, monkeypatch, tmp_path):
    """The other order: B's hook arrives after A's has flipped the row. The
    plain read already turned it away; the claim must not change that."""
    tus_dir = tmp_path / "tus"
    tus_dir.mkdir()
    monkeypatch.setattr(settings, "TUS_UPLOAD_DIR", str(tus_dir))
    monkeypatch.setattr(settings, "STORAGE_ROOT", str(tmp_path / "files"))
    owner = make_user(email="up@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.flush()
    db.add(
        File(
            id=_FILE_ID,
            share_id=share.id,
            original_filename="a.bin",
            mime_type="application/octet-stream",
            size_bytes=4,
            state=FileState.uploading,
            uploaded_by_id=owner.id,
        )
    )
    db.commit()
    (tus_dir / "uploadA").write_bytes(b"GOOD")
    (tus_dir / "uploadB").write_bytes(b"EVIL")
    scans: list[tuple] = []
    monkeypatch.setattr(job_queue, "enqueue", lambda name, *args, **_kw: scans.append((name, *args)))

    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))
    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadB", 4))

    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert Path(row.storage_path).read_bytes() == b"GOOD"
    assert (tus_dir / "uploadB").read_bytes() == b"EVIL"
    assert scans == [("av_scan_file", _FILE_ID)]


def _uploading(db, make_user, monkeypatch, tmp_path):
    tus_dir = tmp_path / "tus"
    tus_dir.mkdir()
    monkeypatch.setattr(settings, "TUS_UPLOAD_DIR", str(tus_dir))
    monkeypatch.setattr(settings, "STORAGE_ROOT", str(tmp_path / "files"))
    owner = make_user(email="up@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.flush()
    db.add(
        File(
            id=_FILE_ID,
            share_id=share.id,
            original_filename="a.bin",
            mime_type="application/octet-stream",
            size_bytes=4,
            state=FileState.uploading,
            uploaded_by_id=owner.id,
        )
    )
    db.commit()
    (tus_dir / "uploadA").write_bytes(b"GOOD")
    (tus_dir / "uploadB").write_bytes(b"EVIL")
    scans: list[tuple] = []
    monkeypatch.setattr(job_queue, "enqueue", lambda name, *args, **_kw: scans.append((name, *args)))
    return owner, share, tus_dir, scans


def _claim_then_fail_the_move(db, monkeypatch, owner, share) -> None:
    """A's post-finish commits its claim, then the move fails (an object-store
    error, a failed copy): tusd got a 500 and will send the hook again."""
    backend = sb.get_storage_backend()
    real_finalize = backend.finalize

    def fails_once(src: str, locator: str) -> None:
        monkeypatch.setattr(backend, "finalize", real_finalize)
        raise OSError("copy failed")

    monkeypatch.setattr(backend, "finalize", fails_once)
    tus_hooks.handle_pre_finish(db, _post_finish(owner.id, share.id, "uploadA", 4, "pre-finish"))
    with pytest.raises(OSError):
        tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))
    db.rollback()


def test_tusds_retry_of_the_same_upload_finishes_the_file(make_user, db, monkeypatch, tmp_path):
    owner, share, _tus_dir, scans = _uploading(db, make_user, monkeypatch, tmp_path)
    _claim_then_fail_the_move(db, monkeypatch, owner, share)

    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))

    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert row.state == FileState.ready_unscanned, "the retry was turned away as another upload"
    assert Path(row.storage_path).read_bytes() == b"GOOD"
    assert scans == [("av_scan_file", _FILE_ID)]


def test_another_upload_cannot_take_over_a_claimed_file(make_user, db, monkeypatch, tmp_path):
    """Its pre-finish restamped the row with its own id, so its post-finish then
    passed the claim as the 'same' upload and moved its bytes over the first."""
    owner, share, tus_dir, scans = _uploading(db, make_user, monkeypatch, tmp_path)
    _claim_then_fail_the_move(db, monkeypatch, owner, share)

    with pytest.raises(AppError) as refused:
        tus_hooks.handle_pre_finish(db, _post_finish(owner.id, share.id, "uploadB", 4, "pre-finish"))
    db.rollback()
    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadB", 4))
    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))

    assert refused.value.code == "FILE_RECORD_MISSING"
    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert row.state == FileState.ready_unscanned
    assert Path(row.storage_path).read_bytes() == b"GOOD"
    assert (tus_dir / "uploadB").read_bytes() == b"EVIL"
    assert scans == [("av_scan_file", _FILE_ID)]


def test_terminating_the_other_upload_mid_finalize_leaves_the_file_alone(
    make_user, db, session_factory, monkeypatch, tmp_path
):
    """Left over from B2-02: the client abandons upload B while upload A of the
    same file is mid-copy. post-terminate read `state == uploading`, marked the
    row `deleted` and released its quota; A's flip then set it back to
    `ready_unscanned` - a stored file charged to nobody."""
    from app.services import quota as quota_svc

    owner, share, _tus_dir, scans = _uploading(db, make_user, monkeypatch, tmp_path)
    released: list[int] = []
    monkeypatch.setattr(quota_svc, "release_bytes", lambda *, user_id, bytes_to_free: released.append(bytes_to_free))
    backend = sb.get_storage_backend()
    real_finalize = backend.finalize

    def b_is_terminated_during_as_copy(src: str, locator: str) -> None:
        monkeypatch.setattr(backend, "finalize", real_finalize)
        other = session_factory()
        try:
            tus_hooks.handle_post_terminate(other, _post_finish(owner.id, share.id, "uploadB", 4, "post-terminate"))
        finally:
            other.close()
        real_finalize(src, locator)

    monkeypatch.setattr(backend, "finalize", b_is_terminated_during_as_copy)

    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))

    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert (row.state, Path(row.storage_path).read_bytes()) == (FileState.ready_unscanned, b"GOOD")
    assert released == [], "the quota of a file that was being stored was released"
    assert scans == [("av_scan_file", _FILE_ID)]


def test_terminating_an_unclaimed_upload_still_ends_the_row(make_user, db, monkeypatch, tmp_path):
    """The control: nothing claimed the row, so the terminate is the end of it."""
    from app.services import quota as quota_svc

    owner, share, _tus_dir, _scans = _uploading(db, make_user, monkeypatch, tmp_path)
    released: list[int] = []
    monkeypatch.setattr(quota_svc, "release_bytes", lambda *, user_id, bytes_to_free: released.append(bytes_to_free))

    tus_hooks.handle_post_terminate(db, _post_finish(owner.id, share.id, "uploadA", 4, "post-terminate"))
    tus_hooks.handle_post_terminate(db, _post_finish(owner.id, share.id, "uploadA", 4, "post-terminate"))

    db.expire_all()
    assert db.get(File, _FILE_ID).state == FileState.deleted
    assert released == [4]


def test_tusds_retry_after_the_commit_was_lost_finishes_the_file(make_user, db, monkeypatch, tmp_path):
    """B2-07: the move went through, the commit after it did not. The working
    file is consumed, so the retry answered UPLOAD_MISSING and the row stayed
    `uploading` - for the stale sweep to delete - while tusd had told the
    uploader the upload succeeded."""
    owner, share, tus_dir, scans = _uploading(db, make_user, monkeypatch, tmp_path)
    tus_hooks.handle_pre_finish(db, _post_finish(owner.id, share.id, "uploadA", 4, "pre-finish"))
    real_commit, calls = db.commit, []

    def commit_fails_after_the_claim():
        calls.append(1)
        if len(calls) == 2:  # 1: finalize's claim; 2: post-finish's own
            raise RuntimeError("lost connection")
        real_commit()

    monkeypatch.setattr(db, "commit", commit_fails_after_the_claim)
    with pytest.raises(RuntimeError):
        tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))
    db.rollback()
    monkeypatch.setattr(db, "commit", real_commit)
    db.expire_all()
    assert db.get(File, _FILE_ID).state == FileState.uploading and not (tus_dir / "uploadA").exists()

    # Another upload's hook may not finish it in the claiming upload's stead.
    with pytest.raises(AppError) as other:
        tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadC", 4))
    db.rollback()
    assert other.value.code == "UPLOAD_MISSING"
    assert db.get(File, _FILE_ID).state == FileState.uploading

    tus_hooks.handle_post_finish(db, _post_finish(owner.id, share.id, "uploadA", 4))

    db.expire_all()
    row = db.get(File, _FILE_ID)
    assert (row.state, Path(row.storage_path).read_bytes()) == (FileState.ready_unscanned, b"GOOD")
    assert scans == [("av_scan_file", _FILE_ID)]
