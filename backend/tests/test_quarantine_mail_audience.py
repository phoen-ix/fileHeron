"""The quarantine mail an admin receives is written for an admin (audit 2026-12-06, B4-10).

With "notify admins on quarantine" on, `quarantine_file` fans the uploader's
payload out to every admin under the same template, and the template addressed
its reader as the uploader: each admin got "Hi Grace, A file you uploaded was
flagged ... contact an admin" (German: "Hallo Grace, Eine Datei, die du
hochgeladen hast ..."). `admin_alerts.notify_admins` now marks every copy it
sends, and the template names the uploader instead.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.file import File, FileState
from app.models.share import Share, ShareKind, ShareState
from app.models.user import Locale, UserRole
from app.services import quarantine as q_svc
from app.services import settings as settings_svc
from app.utils.timeutil import utc_now

# What only the uploader may be told, per locale.
_TO_THE_UPLOADER = {
    Locale.en: ("Hi Grace", "you uploaded", "contact an admin"),
    Locale.de: ("Guten Tag Grace", "die Sie hochgeladen haben", "wenden Sie sich an einen Administrator"),
}


def _quarantine_and_collect_mail(db, uploader, tmp_path, monkeypatch) -> dict[str, dict]:
    settings_svc.set_value(db, key=settings_svc.Keys.QUARANTINE_NOTIFY_ADMINS, value="true", actor=None)
    share = Share(
        created_by_id=uploader.id,
        kind=ShareKind.outbound,
        expires_at=utc_now() + timedelta(hours=1),
        state=ShareState.active,
    )
    db.add(share)
    db.flush()
    on_disk = tmp_path / "f.bin"
    on_disk.write_bytes(b"x")
    f = File(
        id="qma-uuid-1",
        share_id=share.id,
        original_filename="invoice.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        state=FileState.ready_unscanned,
        storage_path=str(on_disk),
        uploaded_by_id=uploader.id,
    )
    db.add(f)
    db.commit()

    mails: dict[str, dict] = {}
    monkeypatch.setattr(
        "app.services.notification.job_queue.enqueue",
        lambda name, *a, **kw: mails.__setitem__(kw["to"], kw) if name == "send_email_job" else None,
    )
    monkeypatch.setattr("app.config.settings.QUARANTINE_DIR", str(tmp_path / "quarantine"))
    q_svc.quarantine_file(db, file=f, signature="Eicar-Test-Signature")
    db.commit()
    return mails


@pytest.mark.parametrize("locale", list(_TO_THE_UPLOADER))
def test_an_admin_is_told_who_uploaded_it_not_greeted_as_the_uploader(db, make_user, tmp_path, monkeypatch, locale):
    uploader = make_user(email="up@test.local", role=UserRole.employee, display_name="Grace Uploader", locale=locale)
    make_user(email="ad@test.local", role=UserRole.admin, display_name="Ada Admin", locale=locale)

    mails = _quarantine_and_collect_mail(db, uploader, tmp_path, monkeypatch)

    admin_mail, own_mail = mails["ad@test.local"], mails["up@test.local"]
    for phrase in _TO_THE_UPLOADER[locale]:
        assert phrase in own_mail["text_body"], f"control: the uploader's own mail lost {phrase!r}"
        assert phrase not in admin_mail["text_body"]
        assert phrase not in admin_mail["html_body"]
    assert "Grace Uploader" in admin_mail["text_body"]
    assert "Grace Uploader" in admin_mail["html_body"]
