"""A config import must not leak the branding logo's bytes (B6-15).

The settings wipe is unfiltered and the backup's own locator keys are never
restored, so every import dropped the rows naming the previous original + PNG
without deleting the blobs - and nothing sweeps app_settings locators. The new
blobs were written before the import committed with no compensation, so a
failed import leaked those too. `upload_branding_logo` has done both halves
since 2026-11-08; the import now does the same.
"""

from __future__ import annotations

import pytest

from app.services import config_backup as cb
from app.services import settings as settings_svc
from app.services.storage_backend import get_storage_backend
from tests.test_config_backup import _admin, _fresh_session

K = settings_svc.Keys


def _store_logo(db, tmp_path, name: str) -> tuple[str, str]:
    backend = get_storage_backend()
    locators = []
    for suffix in ("orig", "png"):
        src = tmp_path / f"{name}-{suffix}.part"
        src.write_bytes(f"{name} {suffix} bytes".encode())
        loc = backend.generate_locator(f"branding-logo-{name}-{suffix}")
        backend.finalize(str(src), loc)
        locators.append(loc)
    settings_svc.set_value(db, key=K.BRANDING_LOGO_LOCATOR, value=locators[0], actor=None)
    settings_svc.set_value(db, key=K.BRANDING_LOGO_PNG_LOCATOR, value=locators[1], actor=None)
    db.commit()
    return locators[0], locators[1]


def _backup(db) -> cb.ParsedBackup:
    raw = cb.build_backup(
        db, categories=["settings_branding"], secret_mode="exclude", passphrase=None, include_env=False
    )
    return cb.parse_backup(raw, passphrase=None)


def _logo(db) -> tuple[str | None, str | None]:
    return settings_svc.get(db, K.BRANDING_LOGO_LOCATOR), settings_svc.get(db, K.BRANDING_LOGO_PNG_LOCATOR)


@pytest.mark.parametrize("backup_has_logo", [True, False], ids=["with-logo", "without-logo"])
def test_an_import_deletes_the_logo_blobs_it_stops_referencing(tmp_path, backup_has_logo):
    src = _fresh_session()
    _admin(src)
    if backup_has_logo:
        _store_logo(src, tmp_path, "src")
    parsed = _backup(src)

    tgt = _fresh_session()
    actor = _admin(tgt)
    old = _store_logo(tgt, tmp_path, "tgt")
    cb.apply_backup(tgt, parsed=parsed, actor=actor, request=None)

    backend = get_storage_backend()
    new = _logo(tgt)
    for loc in old:
        assert not backend.exists(loc), f"the replaced logo blob {loc} was left behind"
    if backup_has_logo:
        assert all(new) and all(backend.exists(loc) for loc in new), "the restored logo must survive"
    else:
        assert new == (None, None)


def test_a_failed_import_takes_its_new_logo_blobs_and_keeps_the_old(tmp_path, monkeypatch):
    src = _fresh_session()
    _admin(src)
    _store_logo(src, tmp_path, "src")
    parsed = _backup(src)

    tgt = _fresh_session()
    actor = _admin(tgt)
    old = _store_logo(tgt, tmp_path, "tgt")
    backend = get_storage_backend()
    written: list[str] = []
    real_finalize = backend.finalize

    def _spy(tmp, locator):
        written.append(locator)
        return real_finalize(tmp, locator)

    def _boom(*_a, **_kw):
        raise RuntimeError("audit write failed")

    monkeypatch.setattr(backend, "finalize", _spy)
    monkeypatch.setattr(cb, "record_audit_event", _boom)
    with pytest.raises(RuntimeError):
        cb.apply_backup(tgt, parsed=parsed, actor=actor, request=None)
    tgt.rollback()  # what get_db does with the exception

    assert len(written) == 2, "the import never wrote the backup's logo"
    for loc in written:
        assert not backend.exists(loc), f"{loc} outlived the import that wrote it"
    assert _logo(tgt) == old
    assert all(backend.exists(loc) for loc in old), "a failed import must not touch the live logo"
