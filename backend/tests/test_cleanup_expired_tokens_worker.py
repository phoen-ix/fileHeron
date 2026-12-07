"""cleanup_expired_tokens worker - soft-revoke expired + hard-delete
revoked-old refresh_tokens. Idempotent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.refresh_token import RefreshToken
from app.models.user import UserRole
from app.workers.cleanup_expired_tokens import cleanup_expired_tokens


def _now():
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


@pytest.mark.asyncio
async def test_worker_soft_revokes_expired_tokens(make_user, db, monkeypatch):
    user = make_user(email="a@test.local", role=UserRole.client)
    now = _now()

    # Active (not expired) - should be left alone.
    active = RefreshToken(
        user_id=user.id,
        token_hash="a" * 64,
        expires_at=now + timedelta(days=7),
    )
    # Expired but not revoked - should be soft-revoked.
    expired = RefreshToken(
        user_id=user.id,
        token_hash="b" * 64,
        expires_at=now - timedelta(seconds=1),
    )
    db.add_all([active, expired])
    db.commit()

    # Patch SessionLocal so the worker uses our test session's engine.
    from app.workers import cleanup_expired_tokens as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)
    db.commit = lambda: None  # the worker will call commit; harmless here
    db.close = lambda: None

    result = await cleanup_expired_tokens(None)
    assert result["soft_revoked"] >= 1
    assert result["deleted"] == 0

    db.refresh(active)
    db.refresh(expired)
    assert active.revoked_at is None
    assert expired.revoked_at is not None


@pytest.mark.asyncio
async def test_worker_hard_deletes_old_revoked_tokens(make_user, db, monkeypatch):
    from app.config import settings as cfg

    user = make_user(email="b@test.local", role=UserRole.client)
    now = _now()
    cutoff = now - timedelta(days=cfg.REFRESH_TOKEN_RETENTION_DAYS + 1)

    very_old_revoked = RefreshToken(
        user_id=user.id,
        token_hash="c" * 64,
        expires_at=now - timedelta(days=60),
        revoked_at=cutoff,
    )
    recently_revoked = RefreshToken(
        user_id=user.id,
        token_hash="d" * 64,
        expires_at=now + timedelta(days=7),
        revoked_at=now - timedelta(days=1),
    )
    db.add_all([very_old_revoked, recently_revoked])
    db.commit()
    very_old_id = very_old_revoked.id
    recent_id = recently_revoked.id

    from app.workers import cleanup_expired_tokens as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)
    db.commit = lambda: None
    db.close = lambda: None

    result = await cleanup_expired_tokens(None)
    assert result["deleted"] >= 1

    # Old revoked token gone; recently-revoked one stays.
    assert db.query(RefreshToken).filter(RefreshToken.id == very_old_id).count() == 0
    assert db.query(RefreshToken).filter(RefreshToken.id == recent_id).count() == 1


@pytest.mark.asyncio
async def test_worker_deletes_settled_email_change_tokens(make_user, db, monkeypatch):
    from app.config import settings as cfg
    from app.models.email_change_token import EmailChangeToken

    user = make_user(email="ec@test.local", role=UserRole.client)
    now = _now()
    old = now - timedelta(days=cfg.REFRESH_TOKEN_RETENTION_DAYS + 1)

    # Settled (used) + past retention → deleted.
    used_old = EmailChangeToken(
        user_id=user.id,
        new_email="n1@test.local",
        new_token_hash="h" * 64,
        created_at=old,
        expires_at=old + timedelta(hours=24),
        used_at=old,
    )
    # Settled (cancelled) + past retention → deleted.
    cancelled_old = EmailChangeToken(
        user_id=user.id,
        new_email="n2@test.local",
        new_token_hash="i" * 64,
        created_at=old,
        expires_at=old + timedelta(hours=24),
        cancelled_at=old,
    )
    # Still pending (recent) → kept.
    pending = EmailChangeToken(
        user_id=user.id,
        new_email="n3@test.local",
        new_token_hash="j" * 64,
        created_at=now,
        expires_at=now + timedelta(hours=24),
    )
    db.add_all([used_old, cancelled_old, pending])
    db.commit()
    pending_id = pending.id

    from app.workers import cleanup_expired_tokens as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)
    db.commit = lambda: None
    db.close = lambda: None

    result = await cleanup_expired_tokens(None)
    assert result["email_change_deleted"] == 2
    assert db.query(EmailChangeToken).count() == 1
    assert db.query(EmailChangeToken).filter(EmailChangeToken.id == pending_id).count() == 1


@pytest.mark.asyncio
async def test_worker_is_idempotent(make_user, db, monkeypatch):
    user = make_user(email="c@test.local", role=UserRole.client)
    now = _now()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash="e" * 64,
            expires_at=now - timedelta(seconds=1),
        )
    )
    db.commit()

    from app.workers import cleanup_expired_tokens as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)
    db.commit = lambda: None
    db.close = lambda: None

    r1 = await cleanup_expired_tokens(None)
    r2 = await cleanup_expired_tokens(None)
    # Second pass finds nothing left to do.
    assert r2["soft_revoked"] == 0
    assert r1["soft_revoked"] >= 1


@pytest.mark.asyncio
async def test_worker_deletes_dead_reset_verify_and_abandoned_change_links(make_user, db, monkeypatch):
    """Every forgot-password for a known address writes a reset row, and nothing
    deleted them (nor verify rows, nor an email change nobody confirmed or
    cancelled): the tables grew for the life of the instance."""
    from app.config import settings as cfg
    from app.models.email_change_token import EmailChangeToken
    from app.models.email_verify_token import EmailVerifyToken
    from app.models.password_reset_token import PasswordResetToken

    user = make_user(email="links@test.local", role=UserRole.client)
    now = _now()
    old = now - timedelta(days=cfg.REFRESH_TOKEN_RETENTION_DAYS + 1)
    recent = now - timedelta(days=1)

    db.add_all(
        [
            PasswordResetToken(
                user_id=user.id, token_hash="p" * 64, created_at=old, expires_at=old + timedelta(hours=1)
            ),
            PasswordResetToken(
                user_id=user.id, token_hash="q" * 64, created_at=old, expires_at=old + timedelta(hours=1), used_at=old
            ),
            PasswordResetToken(user_id=user.id, token_hash="r" * 64, created_at=recent, expires_at=recent),
            EmailVerifyToken(
                user_id=user.id, token_hash="s" * 64, created_at=old, expires_at=old + timedelta(hours=24)
            ),
            EmailVerifyToken(user_id=user.id, token_hash="t" * 64, created_at=recent, expires_at=recent),
            EmailChangeToken(
                user_id=user.id,
                new_email="gone@test.local",
                new_token_hash="u" * 64,
                created_at=old,
                expires_at=old + timedelta(hours=24),
            ),
            EmailChangeToken(
                user_id=user.id,
                new_email="kept@test.local",
                new_token_hash="v" * 64,
                created_at=recent,
                expires_at=recent,
            ),
        ]
    )
    db.commit()

    from app.workers import cleanup_expired_tokens as worker_mod

    monkeypatch.setattr(worker_mod, "SessionLocal", lambda: db)
    db.commit = lambda: None
    db.close = lambda: None

    result = await cleanup_expired_tokens(None)

    assert (result["password_reset_deleted"], result["email_verify_deleted"], result["email_change_deleted"]) == (
        2,
        1,
        1,
    )
    assert [t.token_hash for t in db.query(PasswordResetToken)] == ["r" * 64]
    assert [t.token_hash for t in db.query(EmailVerifyToken)] == ["t" * 64]
    assert [t.new_email for t in db.query(EmailChangeToken)] == ["kept@test.local"]
