"""A user the import cannot delete is erased after it commits - and when that
erasure fails, the account must not be left able to sign in (audit B6-03).

Deferral is the ordinary path for staff who ever invited someone:
`invite_tokens.created_by_id` is NOT NULL with no ORM cascade, so the hard
delete fails and `apply_backup` queues an `erase_user` for after its commit.
Nothing disabled the account in between, so an erasure that then failed (one of
their files would not unlink) left the person's email, password hash and an
ENABLED account - only their sessions were gone - while the import result said
the account was "still present and disabled".
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.middleware.errors import AppError
from app.models.audit_log import AuditEventType, AuditLog
from app.models.invite_token import InviteToken
from app.models.user import User, UserRole
from app.services import config_backup as cb
from app.services import erasure
from app.utils.crypto import argon2_hash, normalize_email
from app.utils.timeutil import utc_now

_PASSWORD = "LeaverPass123!"


def _admin(db) -> User:
    u = User(email="admin@test.local", password_hash=argon2_hash("x"), display_name="Admin", role=UserRole.admin)
    db.add(u)
    db.commit()
    return u


def _leaver_who_invited_someone(db) -> User:
    u = User(
        email=normalize_email("leaver@test.local"),
        password_hash=argon2_hash(_PASSWORD),
        display_name="Leaver",
        role=UserRole.employee,
        email_verified=True,
    )
    db.add(u)
    db.commit()
    db.add(
        InviteToken(
            token_hash="a" * 64,
            email="invitee@test.local",
            target_role=UserRole.client,
            created_by_id=u.id,
            expires_at=utc_now() + timedelta(days=1),
        )
    )
    db.commit()
    return u


def _import_a_backup_without_them(db, monkeypatch=None, *, erasure_fails=False):
    actor = _admin(db)
    raw = cb.build_backup(db, categories=["users"], secret_mode="exclude", passphrase=None, include_env=False)
    leaver = _leaver_who_invited_someone(db)
    if erasure_fails:

        def _fails(*_a, **_kw):
            raise AppError(500, "ERASURE_FILE_DELETE_FAILED", "1 file(s) failed to delete; aborting erasure.")

        monkeypatch.setattr(cb, "erase_user", _fails)
    summary = cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()
    db.expire_all()
    return db.get(User, leaver.id), summary


def _failure_records(db) -> list[AuditLog]:
    return [
        row
        for row in db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.user_disabled.value)
        if (row.extra or {}).get("erasure_failed")
    ]


def test_the_purge_of_an_inviting_user_is_deferred_and_then_erases_them(db):
    """The control: the path the failure below branches off."""
    leaver, summary = _import_a_backup_without_them(db)

    assert summary.purged_users == ["leaver@test.local (deferred)"]
    assert erasure.is_erased(leaver)
    assert not any("could not be erased" in w for w in summary.warnings), summary.warnings
    assert not _failure_records(db)


def test_a_failed_deferred_erasure_leaves_the_account_disabled(db, monkeypatch):
    leaver, summary = _import_a_backup_without_them(db, monkeypatch, erasure_fails=True)

    assert not erasure.is_erased(leaver), "the premise: the erasure did not run"
    assert leaver.is_disabled is True


@pytest.mark.asyncio
async def test_a_failed_deferred_erasure_leaves_nobody_able_to_sign_in(db, monkeypatch, client):
    leaver, _summary = _import_a_backup_without_them(db, monkeypatch, erasure_fails=True)
    assert leaver.password_hash, "the premise: the account kept its password"

    resp = await client.post("/api/auth/login", json={"email": "leaver@test.local", "password": _PASSWORD})

    assert resp.status_code != 200, resp.text
    assert "access_token" not in resp.json()


def test_the_result_says_what_happened_to_them(db, monkeypatch):
    _leaver, summary = _import_a_backup_without_them(db, monkeypatch, erasure_fails=True)

    [warning] = [w for w in summary.warnings if "could not be erased" in w]
    assert "leaver@test.local" in warning
    assert "ERASURE_FILE_DELETE_FAILED" in warning
    assert "disabled and signed out" in warning


def test_a_failed_deferred_erasure_leaves_a_record_that_outlives_the_response(db, monkeypatch):
    """The warning above exists only in the import's response - lost when a
    long import outlives the proxy's 60 s - and in a log line, which is not a
    record. The account is disabled and NOT erased, and nothing else says a
    purge is still owed (review R3)."""
    leaver, _summary = _import_a_backup_without_them(db, monkeypatch, erasure_fails=True)

    [row] = _failure_records(db)
    assert (row.target_type, row.target_id) == ("user", str(leaver.id))
    assert row.extra == {
        "changes": {"is_disabled": True},
        "via": "config_import",
        "erasure_failed": "ERASURE_FILE_DELETE_FAILED",
    }
