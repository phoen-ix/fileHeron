"""scripts/restore_validate.py reads storage through the backend, and refuses an
empty database (audit 2026-12, I1-06 / I1-07).

* On S3 a `storage_path` is an object key. Opened as a path it resolves under
  /app, so every live file read as missing and the weekly drill failed every
  Sunday on any S3 instance that held files.
* A db.sql that declared no tables passed the drill's table-count check (fixed in
  restore_drill_e2e.sh, pinned in tests/infra/test_ops_scripts.py), alembic then
  built an empty schema, and every check here passed on zero rows. A live
  instance always has an account.

The script's own `main()` runs against the test database (conftest rebinds
SessionLocal), with moto standing in for the bucket.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import storage_backend as sb

SCRIPT = next(
    p
    for p in (
        Path("/src/scripts/restore_validate.py"),
        Path(__file__).resolve().parents[2] / "scripts" / "restore_validate.py",
    )
    if p.is_file()
)
_BUCKET = "fh-restore-validate"


@pytest.fixture(scope="module")
def rv():
    spec = importlib.util.spec_from_file_location("restore_validate_storage_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def s3(monkeypatch):
    for k, v in {
        "STORAGE_BACKEND": "s3",
        "S3_BUCKET": _BUCKET,
        "S3_REGION": "us-east-1",
        "S3_ACCESS_KEY_ID": "test",
        "S3_SECRET_ACCESS_KEY": "test",
        "S3_KEY_PREFIX": "",
    }.items():
        monkeypatch.setattr(f"app.config.settings.{k}", v)
    sb.reset_storage_backend_cache()
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=_BUCKET)
        yield client
    sb.reset_storage_backend_cache()


def _file_row(db, make_user, tmp_path, *, store: bool) -> File:
    u = make_user(email="rv-store@test.local", role=UserRole.employee)
    sh = Share(created_by_id=u.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(sh)
    db.flush()
    backend = sb.get_storage_backend()
    locator = backend.generate_locator("rv-object")
    if store:
        src = tmp_path / "upload.part"
        src.write_bytes(b"restored bytes")
        backend.finalize(str(src), locator)
    f = File(
        share_id=sh.id,
        original_filename="r.bin",
        size_bytes=14,
        uploaded_by_id=u.id,
        state=FileState.clean,
        storage_path=locator,
    )
    db.add(f)
    db.commit()
    return f


def test_an_object_in_the_bucket_is_present(rv, db, make_user, tmp_path, s3, capsys):
    f = _file_row(db, make_user, tmp_path, store=True)
    assert not Path(f.storage_path).is_file(), "vacuity: the key must not also be a path the old check could open"
    rv.main()
    out = capsys.readouterr().out
    assert "PASS: all 1 live files exist in storage" in out, out


def test_an_object_missing_from_the_bucket_still_fails(rv, db, make_user, tmp_path, s3, capsys):
    f = _file_row(db, make_user, tmp_path, store=False)
    rv.main()
    out = capsys.readouterr().out
    assert "FAIL: all 1 live files exist in storage" in out and f.id in out, out


def test_a_local_file_is_still_checked_on_disk(rv, db, make_user, tmp_path, capsys):
    f = _file_row(db, make_user, tmp_path, store=True)
    assert Path(f.storage_path).is_file(), "vacuity: the local backend stores a path"
    rv.main()
    assert "PASS: all 1 live files exist in storage" in capsys.readouterr().out
    Path(f.storage_path).unlink()
    rv.main()
    assert "FAIL: all 1 live files exist in storage" in capsys.readouterr().out


def test_an_image_without_the_storage_backend_falls_back_to_the_path(rv, monkeypatch, tmp_path):
    import sys

    # A context, not the test-wide patch: conftest's autouse teardown imports
    # the storage backend again.
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "app.services.storage_backend", None)
        exists = rv._file_exists_check()
    present = tmp_path / "f.bin"
    present.write_bytes(b"x")
    assert exists(str(present)) and not exists(str(tmp_path / "gone.bin"))


def test_a_database_with_no_accounts_fails(rv, db, capsys):
    assert rv.main() == 1  # never 0 on an empty instance, whatever else holds
    out = capsys.readouterr().out
    assert "FAIL: the restored database holds accounts" in out, out


def test_a_database_with_an_account_passes_that_check(rv, db, make_user, capsys):
    make_user(email="admin@test.local", role=UserRole.admin)
    rv.main()
    assert "PASS: the restored database holds accounts" in capsys.readouterr().out
