"""clamd's "could not look inside" verdicts release a file UNSCANNED.

With clamd's defaults a password-protected archive or document, an archive
member past MaxFileSize and an archive nested past MaxRecursion all came back
"OK", and the file was stored `clean` - a verdict clamd never produced (audit
2026-12, B2-14). clamd.conf now asks clamd to say so (Heuristics.Encrypted.*,
Heuristics.Limits.Exceeded.*), and the worker releases such a file flagged
`av_unscanned`: downloadable, shown as not scanned, never quarantined.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.config import settings
from app.models.audit_log import AuditEventType, AuditLog
from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import av_scan as av_scan_svc
from app.services.av_scan import ScanResult
from app.workers.av_scan import av_scan_file

_CLAMD_CONF = Path(__file__).resolve().parents[2] / "docker" / "clamav" / "clamd.conf"

# Every name of the two families in libclamav 1.5 (`strings libclamav.so.12`).
_COULD_NOT_READ = {
    "Heuristics.Encrypted.Zip": "encrypted_content",
    "Heuristics.Encrypted.RAR": "encrypted_content",
    "Heuristics.Encrypted.7Zip": "encrypted_content",
    "Heuristics.Encrypted.EGG": "encrypted_content",
    "Heuristics.Encrypted.PDF": "encrypted_content",
    "Heuristics.Encrypted.OLE2": "encrypted_content",
    "Heuristics.Limits.Exceeded.MaxFileSize": "exceeds_clamd_limits",
    "Heuristics.Limits.Exceeded.MaxScanSize": "exceeds_clamd_limits",
    "Heuristics.Limits.Exceeded.MaxFiles": "exceeds_clamd_limits",
    "Heuristics.Limits.Exceeded.MaxRecursion": "exceeds_clamd_limits",
    "Heuristics.Limits.Exceeded.MaxScanTime": "exceeds_clamd_limits",
    "Heuristics.Limits.Exceeded.EmailMIMEPartsPerMessage": "exceeds_clamd_limits",
}
_REAL_DETECTIONS = (
    "Eicar-Test-Signature",
    "Win.Trojan.Agent-123",
    "Heuristics.Phishing.Email.SpoofedDomain",
    "Heuristics.OLE2.ContainsMacros",
    "Heuristics.Broken.Executable",
)


def test_the_could_not_read_verdicts_map_to_unscanned_and_real_ones_do_not():
    parsed = {
        name: av_scan_svc.unscanned_reason(av_scan_svc._parse_reply(f"stream: {name} FOUND", "stream").signature)
        for name in (*_COULD_NOT_READ, *_REAL_DETECTIONS)
    }
    assert parsed == {**_COULD_NOT_READ, **dict.fromkeys(_REAL_DETECTIONS)}


def test_clamd_is_asked_to_say_when_it_could_not_read_the_content():
    options = {}
    for line in _CLAMD_CONF.read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.strip().partition(" ")
            options[key] = value.strip()
    assert {
        k: options.get(k) for k in ("AlertEncryptedArchive", "AlertEncryptedDoc", "AlertExceedsMax")
    } == dict.fromkeys(("AlertEncryptedArchive", "AlertEncryptedDoc", "AlertExceedsMax"), "yes")
    # On, a heuristic would end the scan before a real signature in the same
    # archive is found - and the file would be released instead of quarantined.
    assert options.get("HeuristicScanPrecedence", "no") == "no"


@pytest.fixture
def stored(db, make_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "AV_SKIP", False)
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.commit()
    path = tmp_path / "invoice.zip"
    path.write_bytes(b"PK\x03\x04encrypted")
    f = File(
        share_id=share.id,
        original_filename="invoice.zip",
        mime_type="application/zip",
        size_bytes=path.stat().st_size,
        storage_path=str(path),
        state=FileState.ready_unscanned,
        uploaded_by_id=owner.id,
        finalized_at=datetime.now(tz=timezone.utc).replace(tzinfo=None),
    )
    db.add(f)
    db.commit()
    return f


def _clamd_says(monkeypatch, signature: str) -> None:
    monkeypatch.setattr(
        av_scan_svc,
        "scan_path",
        lambda p: ScanResult(state="infected", signature=signature, raw=f"{p}: {signature} FOUND"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("signature", "reason"),
    [
        ("Heuristics.Encrypted.Zip", "encrypted_content"),
        ("Heuristics.Limits.Exceeded.MaxRecursion", "exceeds_clamd_limits"),
    ],
)
async def test_an_encrypted_or_over_limit_archive_is_served_unscanned(db, stored, monkeypatch, signature, reason):
    _clamd_says(monkeypatch, signature)

    result = await av_scan_file({}, stored.id)

    db.expire_all()
    f = db.get(File, stored.id)
    assert (f.state, f.av_unscanned, f.storage_path) == (FileState.clean, True, stored.storage_path)
    assert db.get(Share, f.share_id).state == ShareState.active
    assert result["av_unscanned"] is True
    row = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.file_served_unscanned).one()
    assert row.extra["reason"] == reason
    assert db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.file_quarantined).count() == 0


@pytest.mark.asyncio
async def test_real_malware_is_still_quarantined_off_the_event_loop(db, stored, monkeypatch, tmp_path):
    """And the move into quarantine - a full copy between the worker's two bind
    mounts - runs in a thread: on the loop it froze every other job in the
    worker for as long as the copy took (side observation B2)."""
    import asyncio

    from app.services.storage_backend import LocalFilesystemBackend

    monkeypatch.setattr(settings, "QUARANTINE_DIR", str(tmp_path / "quarantine"))
    _clamd_says(monkeypatch, "Win.Trojan.Agent-123")
    real_move, moved_on_loop = LocalFilesystemBackend.move, []

    def _move(self, src, dst):
        try:
            asyncio.get_running_loop()
            moved_on_loop.append(True)
        except RuntimeError:
            moved_on_loop.append(False)
        real_move(self, src, dst)

    monkeypatch.setattr(LocalFilesystemBackend, "move", _move)

    await av_scan_file({}, stored.id)

    db.expire_all()
    f = db.get(File, stored.id)
    assert f.state == FileState.infected
    # Named by the file id outright: with quarantines overlapping in threads, a
    # "take the bare name if it is free" check let two same-name files both
    # find it free, and the second move overwrote the first's copy.
    assert f.storage_path == str(tmp_path / "quarantine" / f.share_id / f"{f.id}__invoice.zip")
    assert moved_on_loop == [False]
