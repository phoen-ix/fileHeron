"""Daily cron: bound the unbounded forensic tables.

`audit_log`, `download_log`, `login_attempts` all use BigInteger PKs
with no retention. On a multi-year deployment they grow without
bound and slow down filtered queries (admin audit-log view, etc.).

This cron does batched DELETEs (10k rows per batch, with a small
sleep between batches to spread the DB load) on rows older than
the per-table retention window. All windows are env-configurable;
set any to 0 to disable that table's pruning.

Note: audit_log retention has compliance implications in regulated
environments. The 365d default is conservative; operators in
PCI/HIPAA/etc. contexts should bump via env.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models.audit_log import AuditEventType, AuditLog
from ..models.download_log import DownloadLog
from ..models.email_log import EmailLog
from ..models.error_log import ErrorLog
from ..models.ip_block import IpBlock
from ..models.login_attempt import LoginAttempt
from ..models.public_link_attempt import PublicLinkAttempt
from ..models.share import Share, ShareState
from ..models.share_external_recipient import ShareExternalRecipient
from ..models.webhook import WebhookDelivery
from ..services.cron_tracker import mark_failed, track_cron
from ..utils.dbresult import updated_rows
from ..utils.timeutil import utc_now

logger = logging.getLogger("fileheron.workers.prune_history")

_BATCH_SIZE = 10_000
_INTER_BATCH_SLEEP_SEC = 5.0


async def _prune_table(table_name: str, days: int, age_column, model, *, keep=None) -> int:
    """DELETE FROM <table> WHERE age_column < cutoff, in batches.

    SQLite doesn't support DELETE … LIMIT, but the test path uses
    SQLite. Fall back to delete-all-matching when LIMIT is unsupported.
    """
    if days <= 0:
        return 0
    cutoff = utc_now() - timedelta(days=days)
    total = 0
    while True:
        db: Session = SessionLocal()
        try:
            q = db.query(model.id).filter(age_column < cutoff)
            if keep is not None:
                q = q.filter(keep)
            ids = [pk for (pk,) in q.limit(_BATCH_SIZE).all()]
            if not ids:
                break
            result = db.execute(delete(model).where(model.id.in_(ids)))
            db.commit()
            total += updated_rows(result) or len(ids)
            if len(ids) < _BATCH_SIZE:
                break
        finally:
            db.close()
        # Yield + brief sleep so we don't monopolize the DB.
        await asyncio.sleep(_INTER_BATCH_SLEEP_SEC)
    if total:
        logger.info("prune_history: %s pruned=%d (older than %dd)", table_name, total, days)
    return total


@track_cron("prune_history")
async def prune_history(_ctx) -> dict:
    # Resolve the admin-tunable retention windows once (kv overlay, env default).
    from ..services import settings_registry as _sr

    _db0 = SessionLocal()
    try:
        audit_days = _sr.effective(_db0, _sr.K.AUDIT_LOG_RETENTION_DAYS)
        download_days = _sr.effective(_db0, _sr.K.DOWNLOAD_LOG_RETENTION_DAYS)
        email_days = _sr.effective(_db0, _sr.K.EMAIL_LOG_RETENTION_DAYS)
        login_days = _sr.effective(_db0, _sr.K.LOGIN_ATTEMPT_RETENTION_DAYS)
        webhook_days = _sr.effective(_db0, _sr.K.WEBHOOK_DELIVERY_RETENTION_DAYS)
        inbound_days = _sr.effective(_db0, _sr.K.IMAP_MESSAGE_RETENTION_DAYS)
        error_days = _sr.effective(_db0, _sr.K.ERROR_LOG_RETENTION_DAYS)
        link_attempt_days = _sr.effective(_db0, _sr.K.PUBLIC_LINK_ATTEMPT_RETENTION_DAYS)
        ip_block_days = _sr.effective(_db0, _sr.K.IP_BLOCK_RETENTION_DAYS)
        secret_days = _sr.effective(_db0, _sr.K.SECRET_RETENTION_DAYS)
    finally:
        _db0.close()
    # `user_erased` rows are the GDPR receipt. `config_backup.apply_backup` is
    # explicitly forbidden from destroying them - and the nightly prune deleted
    # them on the ordinary retention clock, so a receipt a regulator or the data
    # subject asked for a year later answered 404 and nothing in the system
    # could reproduce the file count or the bytes (audit #2).
    audit_pruned = await _prune_table(
        "audit_log",
        audit_days,
        AuditLog.created_at,
        AuditLog,
        keep=AuditLog.event_type != AuditEventType.user_erased.value,
    )
    download_pruned = await _prune_table("download_log", download_days, DownloadLog.accessed_at, DownloadLog)
    email_pruned = await _prune_table("email_log", email_days, EmailLog.created_at, EmailLog)
    login_pruned = await _prune_table(
        "login_attempts",
        login_days,
        LoginAttempt.attempted_at,
        LoginAttempt,
    )
    webhook_pruned = await _prune_table("webhook_deliveries", webhook_days, WebhookDelivery.created_at, WebhookDelivery)
    error_pruned = await _prune_table("error_log", error_days, ErrorLog.created_at, ErrorLog)
    # Every unlock attempt against a password-protected public link writes a row
    # here, and nothing ever removed one: the only cascade is from the parent
    # link, and revoke() does not delete that. The rows carry client IPs, so a
    # product that ships right-to-erasure was accumulating identifiable data for
    # the life of the instance with no retention at all (audit 2026-07-30).
    link_attempt_pruned = await _prune_table(
        "public_link_password_attempts",
        link_attempt_days,
        PublicLinkAttempt.attempted_at,
        PublicLinkAttempt,
    )
    # Scan-guard blocks carry a client IP, so they get a retention window like
    # every other IP-bearing table here. `keep` is belt-and-braces: a row is only
    # ever removed once it has also EXPIRED, so a long-lived block can never be
    # pruned out from under the cache while it is still in force.
    ip_block_pruned = await _prune_table(
        "ip_blocks",
        ip_block_days,
        IpBlock.created_at,
        IpBlock,
        keep=IpBlock.expires_at < utc_now(),
    )
    inbound_pruned, undeleted_blobs = await _prune_inbound(inbound_days)
    external_pruned = _prune_ended_external_recipients()
    secrets_pruned = _prune_ended_secrets(secret_days)
    requests_pruned = _prune_ended_secret_requests(secret_days)
    out = {
        "public_link_password_attempts": link_attempt_pruned,
        "audit_log": audit_pruned,
        "download_log": download_pruned,
        "email_log": email_pruned,
        "login_attempts": login_pruned,
        "webhook_deliveries": webhook_pruned,
        "error_log": error_pruned,
        "ip_blocks": ip_block_pruned,
        "inbound_messages": inbound_pruned,
        "share_external_recipients": external_pruned,
        "secrets": secrets_pruned,
        "secret_requests": requests_pruned,
    }
    if undeleted_blobs:
        return mark_failed(out, f"{len(undeleted_blobs)} inbound attachment blob(s) not deleted: {undeleted_blobs[0]}")
    return out


# A share in one of these states can never send its link again: the bytes are
# gone or going, and nothing revives it. `rejected` is NOT here - a rejected
# share can be resubmitted, and its addresses have not been mailed yet.
_ENDED_SHARE_STATES = (
    ShareState.expired,
    ShareState.revoked,
    ShareState.deleted,
    ShareState.failed,
)


def _prune_ended_external_recipients() -> int:
    """Forget the addresses a share without an account was mailed to, once the
    share has ended. They belong to people with no account, whom
    `erase_user` cannot reach, so the share's life is their retention; the
    mail log keeps the record of the send for its own window. Not age-based
    like the tables above - an ended share has no further use for them."""
    db: Session = SessionLocal()
    try:
        ended = select(Share.id).where(Share.state.in_(_ENDED_SHARE_STATES))
        result = db.execute(delete(ShareExternalRecipient).where(ShareExternalRecipient.share_id.in_(ended)))
        db.commit()
        removed = updated_rows(result) or 0
    finally:
        db.close()
    if removed:
        logger.info("prune_history: share_external_recipients pruned=%d", removed)
    return removed


def _prune_ended_secrets(days: int) -> int:
    """Delete the records of secrets that ended more than `days` ago - their
    recipients, the addresses they were mailed to and their view log, which
    carries client IPs. The content went the moment each one ended; this is
    the rest. 0 keeps them. Batched, one commit per batch."""
    if days <= 0:
        return 0
    from ..services import secret as secret_svc

    total = 0
    db: Session = SessionLocal()
    try:
        while True:
            n = secret_svc.prune_ended(db, older_than_days=days, batch=500)
            db.commit()
            total += n
            if n < 500:
                break
    finally:
        db.close()
    if total:
        logger.info("prune_history: secrets pruned=%d", total)
    return total


def _prune_ended_secret_requests(days: int) -> int:
    """Delete secret requests that ended more than `days` ago, with their
    targets (addresses included). An answer stands on its own and keeps its
    own retention. 0 keeps them. Batched, one commit per batch."""
    if days <= 0:
        return 0
    from ..services import secret_request as request_svc

    total = 0
    db: Session = SessionLocal()
    try:
        while True:
            n = request_svc.prune_ended(db, older_than_days=days, batch=500)
            db.commit()
            total += n
            if n < 500:
                break
    finally:
        db.close()
    if total:
        logger.info("prune_history: secret requests pruned=%d", total)
    return total


async def _prune_inbound(days: int) -> tuple[int, list[str]]:
    """Prune inbound messages older than ``days``: the rows, then their
    attachment blobs (the DB cascade only removes rows). Returns
    ``(rows pruned, blobs that could not be deleted)``.

    Rows first, bytes after - the order every deferred purge in the codebase
    keeps - and the unlink goes through `file.purge_locators`, so a blob that
    will not unlink leaves a `file_purge_failed` audit row: no sweeper walks
    inbound locators, so that row is the only trace of orphaned bytes.

    BATCH BY BATCH: each batch's keys are read with its rows, and its blobs are
    purged right after its commit, before the next await. Collecting every key
    up front and purging once at the end meant a job cancelled between batches
    (the job timeout, a worker restart from a nightly update, a DB error) had
    committed deletes whose blobs nothing would ever purge - the retry only
    finds keys of rows that still exist. One cutoff serves both reads, which
    two separate ones did not.
    """
    if days <= 0:
        return 0, []
    from ..models.inbound_attachment import InboundAttachment
    from ..models.inbound_message import InboundMessage
    from ..services import file as file_svc

    cutoff = utc_now() - timedelta(days=days)
    pruned = 0
    undeleted: list[str] = []
    while True:
        db: Session = SessionLocal()
        try:
            ids = [
                pk
                for (pk,) in db.query(InboundMessage.id)
                .filter(InboundMessage.created_at < cutoff)
                .limit(_BATCH_SIZE)
                .all()
            ]
            if not ids:
                break
            keys = [
                k
                for (k,) in db.query(InboundAttachment.storage_key).filter(InboundAttachment.message_id.in_(ids)).all()
            ]
            result = db.execute(delete(InboundMessage).where(InboundMessage.id.in_(ids)))
            db.commit()
            pruned += updated_rows(result) or len(ids)
            if keys:
                undeleted += file_svc.purge_locators(db, keys, reason="prune_history_inbound")
            if len(ids) < _BATCH_SIZE:
                break
        finally:
            db.close()
        await asyncio.sleep(_INTER_BATCH_SLEEP_SEC)
    if pruned:
        logger.info("prune_history: inbound_messages pruned=%d (older than %dd)", pruned, days)
    return pruned, undeleted
