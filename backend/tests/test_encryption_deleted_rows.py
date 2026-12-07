"""A deleted file is not an encrypted file any more.

`hard_delete` and the expiry path flip the row to `deleted` and keep its
locator and key columns (the bytes go after the commit), so counting rows with
an `enc_version` counted every encrypted file ever deleted: Rollback answered
ROLLBACK_BLOCKED_BY_ENCRYPTION for good, and the decrypt script meant to clear
that failed on each of them - no bytes left to read - and exited 1 on every run
while the admin page said 0 (audit 2026-12-06, B2-03).
"""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path

import pytest

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import file as file_svc
from app.services import file_encryption as fe
from app.services import release_apply
from app.services import storage_backend as sb
from app.utils import file_crypto
from tests._encryption_helpers import encrypt_row, store_plain

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "decrypt_files_at_rest.py"
DATA = os.urandom(file_crypto.CHUNK_SIZE + 10)
# The revision before encryption at rest: a release there cannot read ciphertext.
BEFORE_ENCRYPTION = "202610020001"


@pytest.fixture(autouse=True)
def _state_dir(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(release_apply, "STATE_DIR", state)
    monkeypatch.setattr(release_apply, "STATE_FILE", state / "current_job.json")
    monkeypatch.setattr(release_apply, "ROLLBACK_FILE", state / "rollback_target.json")
    release_apply.ROLLBACK_FILE.write_text(json.dumps({"tag": "v2.24.0", "alembic_head": BEFORE_ENCRYPTION}))


@pytest.fixture
def encrypted(db, make_user):
    u = make_user(email="del@test.local", role=UserRole.employee)
    sh = Share(created_by_id=u.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(sh)
    db.flush()

    def _make(state: FileState = FileState.clean) -> File:
        f = File(
            share_id=sh.id,
            original_filename="d.bin",
            size_bytes=len(DATA),
            uploaded_by_id=u.id,
            state=state,
            storage_path=store_plain(DATA, name="del"),
        )
        db.add(f)
        db.commit()
        encrypt_row(db, f)
        return f

    return _make


def _delete_both_ways(db, deleted: File, expired: File) -> None:
    """The two delete paths, each with its bytes purged after the commit."""
    locator = file_svc.hard_delete(db, file=deleted, purge=False)
    entry = file_svc.mark_deleted_for_expiry(db, file=expired)
    db.commit()
    assert file_svc.purge_locators(db, [locator], reason="test") == []
    file_svc.purge_expired_bytes(db, [entry], reason="test")


def _run(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["decrypt_files_at_rest.py", *argv])
    try:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_deleted_files_do_not_block_a_rollback(db, encrypted):
    deleted, expired, quarantined = encrypted(), encrypted(), encrypted(FileState.infected)
    assert fe.count_encrypted(db) == 3

    _delete_both_ways(db, deleted, expired)

    for row in (deleted, expired):
        db.refresh(row)
        assert row.state == FileState.deleted
        assert row.enc_version is not None and row.storage_path, "premise: a delete keeps both columns"
        assert not sb.get_storage_backend().exists(row.storage_path)
    # A quarantined file still has its bytes: it counts, and it blocks.
    assert fe.count_encrypted(db) == 1
    with pytest.raises(Exception) as exc:
        release_apply.assert_rollback_can_read_files(db)
    assert exc.value.details == {"encrypted": 1, "target_tag": "v2.24.0"}

    quarantined.state, quarantined.storage_path = FileState.deleted, None
    db.commit()
    assert fe.count_encrypted(db) == 0
    release_apply.assert_rollback_can_read_files(db)


def test_the_decrypt_script_finishes_past_deleted_files(monkeypatch, db, encrypted, capsys):
    live, deleted, expired = encrypted(), encrypted(), encrypted()
    _delete_both_ways(db, deleted, expired)

    assert _run(monkeypatch) == 0
    out = capsys.readouterr()
    assert "1 stored object(s) are encrypted at rest." in out.out
    assert "Decrypted 1; failed 0; still encrypted 0." in out.out
    assert out.err == ""
    db.refresh(live)
    assert live.enc_version is None
    with sb.get_storage_backend().open(live.storage_path) as fh:
        assert fh.read() == DATA
