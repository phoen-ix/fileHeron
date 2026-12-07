"""Hourly cron: auth-token housekeeping.

Passes per run:

1. **Soft-revoke**: any refresh_token whose ``expires_at < now`` and is
   not yet revoked gets ``revoked_at`` set. This stops them appearing in
   the `/account/sessions` list (which already filters on
   `expires_at > now`, so this is mostly belt-and-suspenders) and gives
   a single timestamp for "when did this finally die" in the audit
   trail.

2. **Hard-delete**: any refresh_token whose ``revoked_at`` is older than
   ``REFRESH_TOKEN_RETENTION_DAYS`` (default 30) is removed. This bounds
   table growth on long-running deploys without losing forensic data
   inside the retention window.

3. **Single-use links**: password-reset, email-verify and email-change rows
   whose life ended (used, cancelled or expired) more than the same retention
   window ago are removed. Every forgot-password for a known address, and
   every forced reset, writes one; nothing else deleted them.

Idempotent: re-running the job picks up no work the second time
because the predicates only match "active and stale" / "revoked and
old enough", both of which are stable once a row is processed.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from ..database import SessionLocal
from ..models.email_change_token import EmailChangeToken
from ..models.email_verify_token import EmailVerifyToken
from ..models.password_reset_token import PasswordResetToken
from ..models.refresh_token import RefreshToken
from ..services.cron_tracker import track_cron
from ..utils.timeutil import utc_now

logger = logging.getLogger("fileheron.workers.cleanup_expired_tokens")


@track_cron("cleanup_expired_tokens")
async def cleanup_expired_tokens(_ctx) -> dict:
    """Soft-revoke past-TTL refresh tokens; hard-delete revoked refresh
    tokens and dead single-use links older than the retention window."""
    db = SessionLocal()
    soft_revoked = 0
    deleted = 0
    try:
        now = utc_now()

        # 1. Past-TTL → soft-revoke. Bulk UPDATE with synchronize_session=False
        #    is safe because we don't use the affected rows in this session.
        soft_revoked = (
            db.query(RefreshToken)
            .filter(
                RefreshToken.expires_at < now,
                RefreshToken.revoked_at.is_(None),
            )
            .update({"revoked_at": now}, synchronize_session=False)
        )

        # 2. Revoked + past retention window → hard-delete.
        from ..services import settings_registry

        cutoff = now - timedelta(days=settings_registry.effective(db, settings_registry.K.REFRESH_TOKEN_RETENTION_DAYS))
        deleted = (
            db.query(RefreshToken)
            .filter(
                RefreshToken.revoked_at.is_not(None),
                RefreshToken.revoked_at < cutoff,
            )
            .delete(synchronize_session=False)
        )

        # 3. Email-change tokens that are settled (used or cancelled) or
        #    expired, past the same retention window → hard-delete. An
        #    abandoned change is never settled, so it stays for forensics only
        #    for the window, like everything else here.
        from sqlalchemy import or_

        ec_deleted = (
            db.query(EmailChangeToken)
            .filter(
                or_(
                    EmailChangeToken.used_at.is_not(None),
                    EmailChangeToken.cancelled_at.is_not(None),
                    EmailChangeToken.expires_at < cutoff,
                ),
                EmailChangeToken.created_at < cutoff,
            )
            .delete(synchronize_session=False)
        )

        # 4. Reset and verify links: single-use and short-lived, so a row whose
        #    expiry is past the window is dead whether it was used or not.
        pr_deleted = (
            db.query(PasswordResetToken)
            .filter(PasswordResetToken.expires_at < cutoff)
            .delete(synchronize_session=False)
        )
        ev_deleted = (
            db.query(EmailVerifyToken).filter(EmailVerifyToken.expires_at < cutoff).delete(synchronize_session=False)
        )

        db.commit()
        if soft_revoked or deleted or ec_deleted or pr_deleted or ev_deleted:
            logger.info(
                "cleanup_expired_tokens: soft_revoked=%d deleted=%d email_change_deleted=%d "
                "password_reset_deleted=%d email_verify_deleted=%d",
                soft_revoked,
                deleted,
                ec_deleted,
                pr_deleted,
                ev_deleted,
            )
        return {
            "soft_revoked": soft_revoked,
            "deleted": deleted,
            "email_change_deleted": ec_deleted,
            "password_reset_deleted": pr_deleted,
            "email_verify_deleted": ev_deleted,
        }
    finally:
        db.close()
