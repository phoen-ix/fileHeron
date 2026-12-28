"""AV scan worker - quarantine flow + state transitions.

Mocks the clamd network call so tests don't need a live ClamAV.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.share_recipient import ShareRecipient
from app.models.user import UserRole
from app.services import av_scan as av_scan_svc
from app.services.av_scan import ScanResult
from app.services.quarantine import quarantine_file
from app.workers.av_scan import av_scan_file


def _now_naive() -> datetime:
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


def _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"hello"):
    """Create a share + file with a real on-disk artifact, in
    ready_unscanned state - exactly what the worker would see."""
    share = Share(
        created_by_id=sender.id,
        kind=ShareKind.outbound,
        subject=None,
        message=None,
        expires_at=_now_naive() + timedelta(hours=1),
        state=ShareState.active,
    )
    db.add(share)
    db.flush()
    db.add(ShareRecipient(share_id=share.id, recipient_user_id=recipient.id))

    on_disk = tmp_path / "file.bin"
    on_disk.write_bytes(content)
    f = File(
        id="testfile-uuid",
        share_id=share.id,
        original_filename="upload.bin",
        mime_type="application/octet-stream",
        size_bytes=len(content),
        state=FileState.ready_unscanned,
        storage_path=str(on_disk),
        uploaded_by_id=sender.id,
    )
    db.add(f)
    db.commit()
    return share, f, on_disk


@pytest.mark.asyncio
async def test_av_scan_clean_marks_file_clean(make_user, db, tmp_path, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, _ = _seed_file_for_scan(db, sender, recipient, tmp_path)

    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda _path: ScanResult(state="clean", signature=None, raw="OK"),
    )
    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file.id)
    assert result["state"] == "clean"
    db.expire_all()
    f_after = db.query(File).filter(File.id == file.id).one()
    assert f_after.state == FileState.clean


@pytest.mark.asyncio
async def test_a_file_clamd_cannot_open_is_streamed_and_released(make_user, db, tmp_path, monkeypatch):
    """The exact reply a 0600 direct upload drew from clamd (2026-11-20). Before
    the fallback the worker answered `error` and the file stayed ready_unscanned
    on every hourly retry; files stored that way before v2.31.1 still exist."""
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, on_disk = _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"payload")

    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda p: ScanResult(state="error", signature=None, raw=f"{p}: Access denied. ERROR"),
    )
    streamed: list[bytes] = []

    def fake_stream(fh):
        streamed.append(fh.read())
        return ScanResult(state="clean", signature=None, raw="stream: OK")

    monkeypatch.setattr(av_scan_svc, "scan_stream", fake_stream)
    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file.id)
    assert streamed == [b"payload"]
    assert result["state"] == "clean"
    db.expire_all()
    assert db.query(File).filter(File.id == file.id).one().state == FileState.clean


@pytest.mark.parametrize(
    "raw",
    [
        "/data/files/x.bin: Access denied. ERROR",
        "/data/files/x.bin: lstat() failed: Permission denied. ERROR",
        "/data/files/x.bin: lstat() failed: No such file or directory. ERROR",
    ],
)
def test_an_open_failure_streams_and_keeps_the_streamed_verdict(tmp_path, monkeypatch, raw):
    from app.services.storage_backend import LocalFilesystemBackend

    stored = tmp_path / "x.bin"
    stored.write_bytes(b"x")
    monkeypatch.setattr(av_scan_svc, "scan_path", lambda _p: ScanResult(state="error", signature=None, raw=raw))
    monkeypatch.setattr(
        av_scan_svc,
        "scan_stream",
        lambda _fh: ScanResult(state="infected", signature="Eicar", raw="stream: Eicar FOUND"),
    )
    result = av_scan_svc.scan_stored(LocalFilesystemBackend(), str(stored))
    assert (result.state, result.signature) == ("infected", "Eicar")


@pytest.mark.parametrize(
    "raw",
    [
        "/data/files/x.bin returned empty reply",  # a socket timeout reads as empty
        "/data/files/x.bin: Can't allocate memory ERROR",
        "/data/files/x.bin: Heuristics.Limits.Exceeded.MaxFileSize ERROR",
    ],
)
def test_any_other_clamd_error_is_returned_without_a_second_scan(tmp_path, monkeypatch, raw):
    """A second full scan after a TIMEOUT would put two SOCKET_TIMEOUT_SEC
    ceilings inside one job_timeout - arq would cancel and retry it forever."""
    from app.services.storage_backend import LocalFilesystemBackend

    stored = tmp_path / "x.bin"
    stored.write_bytes(b"x")
    monkeypatch.setattr(av_scan_svc, "scan_path", lambda _p: ScanResult(state="error", signature=None, raw=raw))

    def must_not_stream(_fh):
        raise AssertionError("streamed after an error that was not an open failure")

    monkeypatch.setattr(av_scan_svc, "scan_stream", must_not_stream)
    result = av_scan_svc.scan_stored(LocalFilesystemBackend(), str(stored))
    assert (result.state, result.raw) == ("error", raw)


@pytest.mark.asyncio
async def test_av_scan_infected_quarantines_and_revokes(make_user, db, tmp_path, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    share, file, on_disk = _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"EICAR_FAKE")

    monkeypatch.setattr(av_scan_svc.settings, "QUARANTINE_DIR", str(tmp_path / "quarantine"))
    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda _path: ScanResult(state="infected", signature="Eicar-Test-Signature", raw="..."),
    )
    # Quarantine reads QUARANTINE_DIR via the storage backend → app.config.settings.
    monkeypatch.setattr("app.config.settings.QUARANTINE_DIR", str(tmp_path / "quarantine"))

    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file.id)
    assert result["state"] == "infected"
    assert result["signature"] == "Eicar-Test-Signature"

    # Original on-disk artifact is gone (moved into quarantine).
    assert not on_disk.exists()
    # File is now in quarantine.
    qdir = tmp_path / "quarantine" / share.id
    assert any(qdir.iterdir())

    db.expire_all()
    f_after = db.query(File).filter(File.id == file.id).one()
    s_after = db.query(Share).filter(Share.id == share.id).one()
    assert f_after.state == FileState.infected
    assert s_after.state == ShareState.revoked


@pytest.mark.asyncio
async def test_av_scan_infected_does_not_resurrect_deleted_file(make_user, db, tmp_path, monkeypatch):
    """Guard: if share expiry deletes the file mid-scan, an 'infected' result must
    not resurrect it (quarantine + revoke a dead share + notify for a gone file).
    Mirrors the clean path's ready_unscanned guard."""
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, _ = _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"EICAR_FAKE")
    file_id = file.id  # capture: the worker closes the (shared) session on exit

    def _scan_then_expire(_path):
        # Simulate share expiry deleting the file WHILE the scan runs.
        db.query(File).filter(File.id == file_id).update({File.state: FileState.deleted}, synchronize_session=False)
        db.commit()
        return ScanResult(state="infected", signature="Eicar-Test-Signature", raw="...")

    monkeypatch.setattr(av_scan_svc, "scan_path", _scan_then_expire)
    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file_id)
    assert result["state"] == "superseded"
    db.expire_all()
    assert db.query(File).filter(File.id == file_id).one().state == FileState.deleted


@pytest.mark.asyncio
async def test_av_scan_oversize_clean_is_not_trusted(make_user, db, tmp_path, monkeypatch):
    """H3: clamd reports 'clean' for a file past its scan limit WITHOUT actually
    scanning it, so that verdict must never be recorded as `clean` alone.

    The RESOLUTION changed in v2.4.0 (audit 2026-07-30). Holding such files at
    ready_unscanned made them permanently undownloadable, and since clamd clamps
    MaxFileSize to INT_MAX (~2 GiB) regardless of clamd.conf, no operator
    configuration could ever release them - which silently broke the advertised
    multi-GB workflow. They are now released (state=clean, so downloadable) but
    marked `av_unscanned`, surfaced in the API/UI and recorded in the audit log.

    The safety property under test is unchanged and is what matters: a clamd
    "clean" on an unscannable file must not be presented as a clean verdict.
    """
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, _ = _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"hello")

    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda _p: ScanResult(state="clean", signature=None, raw="OK"),
    )
    # Treat the 5-byte file as 'oversize' for the test.
    monkeypatch.setattr("app.config.settings.AV_MAX_SCAN_BYTES", 2)
    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file.id)
    assert result["av_unscanned"] is True
    db.expire_all()
    f_after = db.query(File).filter(File.id == file.id).one()
    # Downloadable, but never passed off as scanned.
    assert f_after.state == FileState.clean
    assert f_after.av_unscanned is True


@pytest.mark.asyncio
async def test_av_scan_skip_in_unexpected_state(make_user, db, tmp_path, monkeypatch):
    """If the file is already clean (e.g. a duplicate enqueue), the
    worker should no-op rather than re-scan."""
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, _ = _seed_file_for_scan(db, sender, recipient, tmp_path)
    file.state = FileState.clean
    db.commit()

    called = []
    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda p: called.append(p) or ScanResult(state="clean", signature=None, raw="OK"),
    )
    from app.workers import av_scan as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)

    result = await av_scan_file(None, file.id)
    assert result.get("skipped") is True
    assert called == []


def test_quarantine_releases_quota_and_audits(make_user, db, tmp_path, monkeypatch):
    """Direct test of services/quarantine.py - bypasses the worker so we
    can confirm the audit + quota plumbing without async."""
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _, file, _ = _seed_file_for_scan(db, sender, recipient, tmp_path, content=b"x" * 1234)
    monkeypatch.setattr("app.config.settings.QUARANTINE_DIR", str(tmp_path / "q"))

    from app.services import quota as quota_svc

    assert quota_svc.storage_used_bytes(db, user_id=sender.id) == 1234

    quarantine_file(db, file=file, signature="Test-Sig")
    db.commit()

    db.expire_all()
    f_after = db.query(File).filter(File.id == file.id).one()
    assert f_after.state == FileState.infected
    # The name promised the quota and nothing here looked at it.
    assert quota_svc.storage_used_bytes(db, user_id=sender.id) == 0

    from app.models.audit_log import AuditEventType, AuditLog

    audits = (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type.in_(
                [
                    AuditEventType.file_quarantined.value,
                    AuditEventType.share_revoked.value,
                ]
            )
        )
        .all()
    )
    assert sorted(a.event_type for a in audits) == sorted(
        [AuditEventType.file_quarantined.value, AuditEventType.share_revoked.value]
    )
