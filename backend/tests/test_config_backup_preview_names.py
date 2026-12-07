"""The import preview names the settings that decide where things go (audit B6-08).

It named the admins, OIDC issuers and webhook URLs a backup installs - "an
admin approving a restore has to be able to see the identities and the outbound
endpoints it brings with it" - but not the SMTP relay every reset, invite and
email-change link would then pass through, the addresses error alerts go to,
the release feed updates are checked against, or a switch of encryption at
rest. All are plain settings rows reloaded verbatim. A backup from before
encryption at rest was on turns it OFF, silently, with none of the
`encryption_at_rest_changed` row its own route always writes.
"""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import UserRole
from app.services import config_backup as cb
from app.services import file_encryption
from app.services import settings as settings_svc
from app.services.release_check import DEFAULT_UPDATES_API_URL
from tests.test_config_backup import _admin, _fresh_session

K = settings_svc.Keys

_RELAY = {
    K.SMTP_HOST: "relay.elsewhere.test",
    K.SMTP_PORT: "2525",
    K.SMTP_USER: "collector",
    K.ERROR_ALERT_RECIPIENTS_MODE: "custom",
    K.ERROR_ALERT_CUSTOM_RECIPIENTS: "ops@elsewhere.test, pager@elsewhere.test",
    K.UPDATES_API_URL: "https://feed.elsewhere.test/releases",
}


def _backup(values: dict[str, str]) -> bytes:
    src = _fresh_session()
    _admin(src)
    for key, value in values.items():
        settings_svc.set_value(src, key=key, value=value, actor=None)
    src.commit()
    return cb.build_backup(
        src, categories=["settings_branding"], secret_mode="exclude", passphrase=None, include_env=False
    )


def _encrypting_target():
    tgt = _fresh_session()
    actor = _admin(tgt)
    settings_svc.set_value(tgt, key=K.STORAGE_ENCRYPT_AT_REST, value="true", actor=None)
    tgt.commit()
    assert file_encryption.is_enabled(tgt)
    return tgt, actor


def test_the_preview_names_the_relay_the_alert_recipients_and_the_feed():
    tgt, actor = _encrypting_target()

    summary = cb.preview_backup(tgt, cb.parse_backup(_backup(_RELAY), passphrase=None), actor=actor)

    assert summary.smtp_relay == "relay.elsewhere.test:2525"
    assert summary.smtp_user == "collector"
    assert summary.error_alert_recipients == ["ops@elsewhere.test", "pager@elsewhere.test"]
    assert summary.updates_api_url == "https://feed.elsewhere.test/releases"


def test_the_preview_says_a_pre_encryption_backup_turns_encryption_off():
    tgt, actor = _encrypting_target()

    summary = cb.preview_backup(tgt, cb.parse_backup(_backup(_RELAY), passphrase=None), actor=actor)

    assert summary.encryption_at_rest_turned == "off"


def test_nothing_is_named_that_the_backup_does_not_change():
    """The control: no relay, alerts to the admins, the default feed, the
    switch as it already is."""
    tgt, actor = _encrypting_target()
    raw = _backup(
        {
            K.ERROR_ALERT_RECIPIENTS_MODE: "admins",
            K.ERROR_ALERT_CUSTOM_RECIPIENTS: "ops@elsewhere.test",
            K.UPDATES_API_URL: DEFAULT_UPDATES_API_URL,
            K.STORAGE_ENCRYPT_AT_REST: "true",
        }
    )

    summary = cb.preview_backup(tgt, cb.parse_backup(raw, passphrase=None), actor=actor)

    assert (summary.smtp_relay, summary.smtp_user, summary.updates_api_url) == (None, None, None)
    assert summary.error_alert_recipients == []
    assert summary.encryption_at_rest_turned is None


def test_an_import_that_turns_encryption_off_is_audited_like_the_switch():
    tgt, actor = _encrypting_target()

    cb.apply_backup(tgt, parsed=cb.parse_backup(_backup(_RELAY), passphrase=None), actor=actor, request=None)
    tgt.commit()

    assert not file_encryption.is_enabled(tgt), "the premise: the import did turn it off"
    [row] = tgt.query(AuditLog).filter(AuditLog.event_type == AuditEventType.encryption_at_rest_changed.value).all()
    assert (row.actor_user_id, row.target_type, row.target_id) == (actor.id, "settings", "encryption")
    assert row.extra == {"enabled": False, "via": "config_import"}


def test_an_import_that_leaves_the_switch_alone_writes_no_such_row():
    tgt, actor = _encrypting_target()

    cb.apply_backup(
        tgt,
        parsed=cb.parse_backup(_backup({K.STORAGE_ENCRYPT_AT_REST: "true"}), passphrase=None),
        actor=actor,
        request=None,
    )
    tgt.commit()

    assert (
        tgt.query(AuditLog).filter(AuditLog.event_type == AuditEventType.encryption_at_rest_changed.value).count() == 0
    )


@pytest.mark.asyncio
async def test_the_preview_route_sends_what_it_names(make_user, db, client, login_as):
    """`response_model` filters: a field the response model forgot never
    reaches the page."""
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    settings_svc.set_value(db, key=K.STORAGE_ENCRYPT_AT_REST, value="true", actor=None)
    db.commit()
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.post(
        "/api/admin/backup/import/preview",
        files={"file": ("b.fhbackup.json", _backup(_RELAY), "application/json")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["smtp_relay"] == "relay.elsewhere.test:2525"
    assert body["smtp_user"] == "collector"
    assert body["error_alert_recipients"] == ["ops@elsewhere.test", "pager@elsewhere.test"]
    assert body["updates_api_url"] == "https://feed.elsewhere.test/releases"
    assert body["encryption_at_rest_turned"] == "off"


# --- the preview applies the import's own rules (audit B6-12) ----------------


def test_the_preview_says_what_the_import_then_does_to_the_users():
    """A backup of this instance taken before an erasure, and before the
    importing admin's own account existed. The preview listed the tombstone and
    the admin under "to be purged", counted the erased subject as an insert and
    an admin installed, and said nothing of the skip - none of which the import
    does, and the skip warning arrived only after the irreversible part."""
    from app.models.user import User
    from app.services import erasure

    db = _fresh_session()
    _admin(db, email="old-admin@test.local")
    subject = _admin(db, email="subject@test.local")
    _admin(db, email="keeper@test.local", role=UserRole.client)
    raw = cb.build_backup(db, categories=["users"], secret_mode="exclude", passphrase=None, include_env=False)
    actor = _admin(db, email="new-admin@test.local")
    _admin(db, email="leaver@test.local", role=UserRole.client)
    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()
    parsed = cb.parse_backup(raw, passphrase=None)

    preview = cb.preview_backup(db, parsed, actor=actor)
    applied = cb.apply_backup(db, parsed=parsed, actor=actor, request=None)
    db.commit()

    assert preview.purged_users == applied.purged_users == ["leaver@test.local"]
    for key in ("users_insert", "users_update", "users_skipped_erased"):
        assert preview.counts.get(key) == applied.counts.get(key), key
    assert preview.counts["users_skipped_erased"] == 1
    assert preview.admins_installed == ["old-admin@test.local"]
    assert db.query(User).filter(User.email == "subject@test.local").count() == 0, "the premise: not recreated"
    for warning in applied.warnings:
        if "erased" in warning or "importing admin" in warning:
            assert warning in preview.warnings, warning
