"""GDPR right-to-erasure flow.

When admin requests erasure of user X:

1. **User row anonymized** - `email` rewritten to
   `erased-<id>@erased.invalid` so it never collides with a future
   signup; `display_name` set to `[erased]`; `password_hash` blanked
   (login impossible); `is_disabled` set true; `oidc_subject` cleared.
2. **Files uploaded by X hard-deleted** - every `files` row where
   `uploaded_by_id == X.id`. Disk unlink + `state=deleted` + audit.
3. **Recipient references kept** - `share_recipients.recipient_user_id`
   stays as the FK; the row's display value is now `[erased]`. The
   sender's data (the share itself, files in it) is preserved.
4. **TOTP / recovery codes / refresh tokens / API tokens / sessions
   wiped** - anything that could grant ongoing access.
5. **Audit event** - `user_erased` with the admin as actor.

The flow is irreversible. Admin UI confirms with a two-step modal that
shows the file count + total bytes about to disappear.
"""

from __future__ import annotations

import json
import logging
import re

from sqlalchemy import String, cast, or_
from sqlalchemy.orm import Session

from ..middleware.errors import AppError
from ..models.api_token import ApiToken
from ..models.audit_log import AuditEventType, AuditLog
from ..models.client_employee_connection import ClientEmployeeConnection
from ..models.download_log import DownloadLog
from ..models.email_change_token import EmailChangeToken
from ..models.email_log import EmailLog
from ..models.email_verify_token import EmailVerifyToken
from ..models.file import File, FileState
from ..models.invite_token import InviteToken
from ..models.known_device import KnownDevice
from ..models.login_attempt import LoginAttempt
from ..models.notification import Notification
from ..models.password_reset_token import PasswordResetToken
from ..models.refresh_token import RefreshToken
from ..models.user import User
from ..models.user_recovery_code import UserRecoveryCode
from ..models.user_totp import UserTOTP
from ..models.user_webauthn_credential import UserWebAuthnCredential
from ..utils.columns import declared_width
from ..utils.timeutil import utc_now
from . import file as file_svc
from . import file_encryption
from .audit import record_audit_event

# The tombstone `erase_user` writes. ONE definition: this was open-coded three
# ways - here, in `email_change.py` and in `analytics.py` as a raw SQL LIKE.
ERASED_EMAIL_DOMAIN = "@erased.invalid"
ERASED_DISPLAY_NAME = "[erased]"
# For query-side filters, which cannot call a Python predicate.
ERASED_EMAIL_LIKE = "erased-%@erased.invalid"
_TOMBSTONE_EMAIL = re.compile(r"erased-\d+@erased\.invalid")


def is_erased(user: User) -> bool:
    """Whether this row is an erasure tombstone rather than a live subject.

    The ADDRESS alone. It also matched the display name `[erased]`, which every
    name writer accepts, so a client who called themself that made their live
    account answer its erasure with 409 ALREADY_ERASED and survive an import
    as a "tombstone" (audit B6-09) - "fail closed" was the wrong direction for
    an erasure. Any digits, not only the row's own id: a tombstone a config
    import brought from another instance is one too."""
    return _TOMBSTONE_EMAIL.fullmatch(user.email or "") is not None


def is_reserved_address(email: str) -> bool:
    """An address no NEW account may take: the tombstone domain, which alone
    marks an account as erased (`is_erased`)."""
    return email.strip().lower().endswith(ERASED_EMAIL_DOMAIN)


logger = logging.getLogger("fileheron.erasure")


def _unlink_tus_partial(tus_upload_id: str) -> None:
    """Remove a tusd working file and its .info sidecar.

    Deliberately duplicates the shape of
    workers/cleanup_stale_uploads._unlink_partial_bytes rather than importing
    it: that helper takes a File and also deletes from the storage backend,
    which hard_delete has already done by the time we get here. Best-effort -
    a failure here must not abort an erasure that has already destroyed
    committed data."""
    from pathlib import Path

    from ..config import settings

    base = Path(settings.TUS_UPLOAD_DIR)
    for p in (base / tus_upload_id, base / f"{tus_upload_id}.info"):
        try:
            if p.is_file():
                p.unlink()
        except OSError as e:
            logger.warning("erasure: tus partial unlink failed %s: %s", p, e)


def _erased_file_totals(db: Session, user_id: int) -> tuple[int, int]:
    """(files, bytes) hard-deleted for this user across EVERY erasure attempt,
    read back from the `file_deleted` audit rows this flow writes.

    Each attempt commits per file, so these rows are the only place the work of
    an aborted attempt survives."""
    # Keyed on the FILE ids, not the audit actor: the actor on these rows is the
    # admin performing the erasure, and a retry may be run by a different one.
    file_ids = {fid for (fid,) in db.query(File.id).filter(File.uploaded_by_id == user_id).all()}
    if not file_ids:
        return 0, 0
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type == AuditEventType.file_deleted.value,
            AuditLog.target_type == "file",
            AuditLog.target_id.in_(file_ids),
        )
        .all()
    )
    seen: dict[str, int] = {}
    for r in rows:
        extra = r.extra or {}
        if extra.get("reason") != "user_erased" or r.target_id is None:
            continue
        # One row per file even if an earlier attempt somehow logged twice.
        seen[r.target_id] = int(extra.get("size_bytes") or 0)
    return len(seen), sum(seen.values())


_ERASURE_LOCK_PREFIX = "fh:erasure:"
_ERASURE_LOCK_TTL_SEC = 1800


def _claim_erasure(user_id: int) -> bool | None:
    """Claim the right to erase `user_id`. False when another run holds it,
    None when Redis is unavailable (fail open - see the call site)."""
    try:
        from ..redis_client import get_redis

        ok = get_redis().set(f"{_ERASURE_LOCK_PREFIX}{user_id}", "1", nx=True, ex=_ERASURE_LOCK_TTL_SEC)
        return bool(ok)
    except Exception:
        logger.warning("erasure: could not take the run lock (redis); proceeding")
        return None


def _release_erasure(user_id: int) -> None:
    try:
        from ..redis_client import get_redis

        get_redis().delete(f"{_ERASURE_LOCK_PREFIX}{user_id}")
    except Exception:
        pass


def erase_user(db: Session, *, actor: User, target: User, request=None) -> dict:
    """Run the erasure. Returns a small summary dict (file count + bytes).

    Caller commits."""
    if target.id == actor.id:
        raise AppError(400, "CANNOT_ERASE_SELF", "An admin cannot erase their own account.")
    # Serialise on the target row BEFORE the already-erased check. `is_erased`
    # was an unsynchronised read, so a double-submitted erase (an impatient
    # click, or two admins acting on the same GDPR request) had both requests
    # pass the check, both walk the file loop, and both release the same quota -
    # producing two conflicting `user_erased` receipts for one person. The
    # second request now blocks here and loses the race cleanly with 409
    # (audit 2026-07-30).
    q = db.query(User).filter(User.id == target.id)
    # The dialect guard is DEAD DEFENCE and the comment that justified it was
    # false: SQLite does not "reject" FOR UPDATE. SQLAlchemy's
    # `SQLiteCompiler.for_update_clause` returns "", compiling it away silently -
    # which the other ten lock sites already prove, since `rate_limit.py` and
    # `routers/public.py` call `with_for_update` with no guard at all on a green
    # SQLite suite. Kept only because removing it is a behaviour-neutral edit to
    # the erasure path and not worth the diff; do not copy this shape.
    #
    # The real framing: production emits FOR UPDATE at eleven sites and the
    # harness at zero, uniformly. `tests/test_mariadb_row_locks.py` is where a
    # lock is actually exercised. The ordering here - lock/re-read BEFORE the
    # erased check - is what removes the race, and is asserted separately.
    if db.bind is not None and db.bind.dialect.name != "sqlite":
        q = q.with_for_update()
    locked = q.one_or_none()
    if locked is None:
        raise AppError(404, "USER_NOT_FOUND", "User not found.")
    target = locked
    if is_erased(target):
        raise AppError(409, "ALREADY_ERASED", "This user has already been erased.")

    # The row lock above does NOT hold for the run: the file loop below commits
    # after every file (deliberately - each unlink is irreversible and a retry
    # must resume cleanly), and the first of those commits releases it. A second
    # erasure started in that window found `email` unchanged, walked the files
    # the first had not reached yet, and released the same bytes from the quota
    # counter twice - so the uploader could exceed their quota until the hourly
    # reconcile - and produced two receipts for one person (audit #2).
    #
    # An application lock outlives the transaction. Fails OPEN by design: with
    # Redis down the row lock is still there for the first file, and refusing
    # every erasure because a cache is unavailable would be worse than the race
    # it prevents.
    lock = _claim_erasure(target.id)
    if lock is False:
        raise AppError(409, "ERASURE_IN_PROGRESS", "An erasure for this user is already running.")
    try:
        return _erase_user_locked(db, actor=actor, target=target, request=request)
    finally:
        if lock:
            _release_erasure(target.id)


def _erase_user_locked(db: Session, *, actor: User, target: User, request=None) -> dict:
    """The body of `erase_user`, under its run lock."""

    # 1. Hard-delete files this user uploaded. If any unlink fails, abort
    # the whole erasure - partial erasure would leave the user
    # half-anonymised AND lie in the receipt PDF that admins hand back.
    # Better: raise, let admin clean the disk, retry.
    # Deliberately NOT filtered on `state != deleted`. By the time an Art.17
    # request arrives, most of a subject's files are already `deleted` - every
    # expiry sweep marks them so and RETAINS original_filename - and nothing
    # ever prunes those rows. Skipping them left the subject's real filenames
    # listable indefinitely through the admin file browser, which drops the
    # state filter under include_inactive and ships a literal "deleted" option
    # in its UI.
    #
    # Including them is safe: hard_delete early-returns on a row already
    # `deleted`, before releasing quota and before writing its audit row, so
    # there is no double credit and no double count. The loop's own
    # deleted_bytes/deleted_count are overwritten further down by
    # _erased_file_totals, which counts audit rows, so an already-deleted file
    # contributes zero to the receipt either way.
    files = db.query(File).filter(File.uploaded_by_id == target.id).all()
    deleted_count = 0
    deleted_bytes = 0
    failed_files: list[str] = []
    for f in files:
        f_bytes = f.size_bytes
        f_id = f.id
        tus_id = f.tus_upload_id
        try:
            # Erasure must destroy quarantined bytes too - the subject's data
            # goes regardless of what the AV made of it.
            file_svc.hard_delete(
                db,
                file=f,
                reason="user_erased",
                actor_user_id=actor.id,
                request=request,
                allow_quarantined=True,
            )
            # An `uploading` row has no storage_path yet, so hard_delete unlinks
            # nothing while the receipt still credits its full declared size.
            # The bytes live in tusd's working directory until
            # cleanup_abandoned_uploads runs - hours later. Mirror
            # cleanup_stale_uploads._unlink_partial_bytes so "erased" is true at
            # the moment we say it (audit 2026-07-30).
            if tus_id:
                _unlink_tus_partial(tus_id)
            # Encryption at rest keeps a swapped file's previous bytes for an
            # hour (a stream may still be reading them). Not the subject's.
            file_encryption.purge_copies_now(db, str(f_id))
            # Commit each deletion durably. hard_delete unlinks the bytes BEFORE
            # marking the row deleted, so if a LATER file's unlink fails (which
            # aborts the whole erasure), a transaction rollback must not revert -
            # and thereby resurrect the DB rows of - files whose bytes are already
            # gone. Per-file commit makes each deletion final and the retry resume
            # cleanly from the failed file.
            # The row is retained as a `deleted` marker, but it kept
            # `original_filename` - and the admin file browser drops the
            # state filter under `include_inactive=true`, so an admin could
            # still list every filename the erased user had ever uploaded
            # (audit 2026-07-30). The marker's job is accounting, not content.
            f.original_filename = "[erased]"
            # The folder is content too (folder uploads, v2.26.0).
            f.relative_dir = None
            f.mime_type = "application/octet-stream"
            db.commit()
            deleted_bytes += f_bytes
            deleted_count += 1
        except OSError:
            db.rollback()
            logger.exception("erasure: hard_delete failed file=%s", f_id)
            failed_files.append(f_id)
    if failed_files:
        raise AppError(
            500,
            "ERASURE_FILE_DELETE_FAILED",
            f"{len(failed_files)} file(s) failed to delete; aborting erasure.",
            details={"failed_file_ids": failed_files},
        )

    # 1b. Revoke the target's still-live shares + their public links. The files
    # above are now deleted, so leaving these active would keep shares (and
    # anonymous public links) alive over dead files - a soft revoke closes them.
    from ..models.public_link import PublicLink
    from ..models.share import Share, ShareState
    from . import public_link as public_link_svc
    from . import share as share_svc

    live_shares = (
        db.query(Share)
        .filter(
            Share.created_by_id == target.id,
            Share.state.in_([ShareState.active, ShareState.pending_approval]),
        )
        .all()
    )
    for s in live_shares:
        link = db.query(PublicLink).filter(PublicLink.share_id == s.id).one_or_none()
        if link is not None and link.revoked_at is None:
            public_link_svc.revoke(db, actor=actor, link=link)
        share_svc.revoke_share(db, user=actor, share=s, request=request)

    # 2. Wipe credentials + tokens.
    db.query(UserTOTP).filter(UserTOTP.user_id == target.id).delete(synchronize_session=False)
    db.query(UserRecoveryCode).filter(UserRecoveryCode.user_id == target.id).delete(synchronize_session=False)
    db.query(RefreshToken).filter(RefreshToken.user_id == target.id).delete(synchronize_session=False)
    db.query(ApiToken).filter(ApiToken.owner_user_id == target.id).delete(synchronize_session=False)
    # WebAuthn credentials are device-bound personal data; anonymise-by-UPDATE
    # never CASCADEs them, so they'd otherwise survive the erasure (audit L13).
    db.query(UserWebAuthnCredential).filter(UserWebAuthnCredential.user_id == target.id).delete(
        synchronize_session=False
    )
    # Pending email-change tokens carry the target's new/old PLAINTEXT email and
    # are never reaped while unsettled - delete them on erasure (audit L12).
    # Every address this person has ever held. Two sources, because neither is
    # complete on its own:
    #   - email_change_tokens.new_email covers addresses they asked to move TO,
    #     including a pending change that never settled. There is no old_email
    #     column; the token only records the destination.
    #   - the `email_changed` audit rows carry both sides of every completed
    #     change, and audit_log is deliberately retained, so it is the only
    #     record of an address they have already moved away from.
    prior_emails: set[str] = set()
    for (addr,) in db.query(EmailChangeToken.new_email).filter(EmailChangeToken.user_id == target.id).all():
        if addr:
            prior_emails.add(addr)
    prior_emails.update(email_change_history(db, target.id))
    db.query(EmailChangeToken).filter(EmailChangeToken.user_id == target.id).delete(synchronize_session=False)

    # 3. Drop ClientEmployeeConnection rows pointing at this user - the
    # FK CASCADE doesn't fire because erasure anonymises rather than
    # deletes the row.
    db.query(ClientEmployeeConnection).filter(
        (ClientEmployeeConnection.client_user_id == target.id)
        | (ClientEmployeeConnection.employee_user_id == target.id)
    ).delete(synchronize_session=False)

    # 3a. And the group memberships, which are what DERIVE those connections.
    # Deleting the connections while leaving the memberships was self-undoing:
    # `connection.recompute_shared_group_connections_for_user` runs whenever
    # any co-member's groups change, reads `_users_sharing_a_group_with`, and
    # recreates a `shared_group` connection to the erased row. Membership is
    # also personal data in its own right - which groups a person belonged to
    # (audit 2026-07-30).
    from ..models.group_member import GroupMember

    pii_purged_group_members = (
        db.query(GroupMember).filter(GroupMember.user_id == target.id).delete(synchronize_session=False)
    )

    # 3b. Purge personal data that lives OUTSIDE the users row. Because
    # erasure anonymises (UPDATE) rather than DELETEs the user, no FK
    # CASCADE fires - these rows would otherwise retain plaintext email /
    # device fingerprints / IPs of a supposedly-erased user (GDPR Art. 17).
    # Captured BEFORE the email is rewritten below so the email-keyed
    # deletes still match.
    original_email = target.email
    # Every address this person has ever held, not just the current one.
    # login_attempts and invite_tokens are keyed by plaintext email, and the
    # email-change history was read (and deleted) a few lines above - so rows
    # written under a previous address survived an erasure that reported
    # itself complete. `_prior_emails` is captured before that delete
    # (audit 2026-07-30).
    all_emails = {original_email, *prior_emails}
    pii_purged: dict[str, int] = {}
    # Plaintext email in invites - both invites sent TO this user and
    # invites this user created (the latter also carry third-party emails).
    pii_purged["invite_tokens"] = (
        db.query(InviteToken)
        .filter(InviteToken.email.in_(all_emails) | (InviteToken.created_by_id == target.id))
        .delete(synchronize_session=False)
    )
    # Device fingerprints (UA hash + IP geohash) are personal data.
    pii_purged["known_devices"] = (
        db.query(KnownDevice).filter(KnownDevice.user_id == target.id).delete(synchronize_session=False)
    )
    # Dangling single-use auth tokens (no PII, but they're this user's).
    db.query(PasswordResetToken).filter(PasswordResetToken.user_id == target.id).delete(synchronize_session=False)
    db.query(EmailVerifyToken).filter(EmailVerifyToken.user_id == target.id).delete(synchronize_session=False)
    # Inbound mailbox: a registered user who replied to a share by email leaves
    # their plaintext sender email + display name in inbound_messages, which
    # stays searchable in the admin inbox indefinitely (Art.17 residue). Scrub
    # the sender identity fields (mirror email_log) but keep the row + body as a
    # business record of received correspondence (audit M7).
    from ..models.inbound_attachment import InboundAttachment
    from ..models.inbound_message import InboundMessage

    # The v1.27 scrub anonymised the message SENDER but left the attachments:
    # their bytes on the storage backend, their filenames in the table, and the
    # admin download route pointing at both. A person who emailed a document in
    # and then exercised Art.17 had the document survive the erasure that
    # reported itself complete (audit 2026-07-30). Unlink the blobs and delete
    # the rows; the message row stays as a business record of correspondence
    # received, which is what the v1.27 decision was actually about.
    sent_from = _ids_at(db, InboundMessage.id, InboundMessage.sender_email, all_emails)
    target_message_ids = [
        mid
        for (mid,) in db.query(InboundMessage.id)
        .filter((InboundMessage.sender_user_id == target.id) | InboundMessage.id.in_(sent_from))
        .all()
    ]
    attachments_purged = 0
    if target_message_ids:
        from .storage_backend import get_storage_backend

        backend = get_storage_backend()
        rows = db.query(InboundAttachment).filter(InboundAttachment.message_id.in_(target_message_ids)).all()
        for att in rows:
            try:
                backend.delete(att.storage_key)
            except Exception as e:
                # Best-effort, like every other unlink in this function past the
                # file loop: an orphaned blob is bad, an aborted erasure that
                # has already destroyed committed data is worse.
                logger.warning(
                    "erasure: inbound attachment unlink failed key=%s: %s",
                    att.storage_key,
                    e,
                )
        attachments_purged = (
            db.query(InboundAttachment)
            .filter(InboundAttachment.message_id.in_(target_message_ids))
            .delete(synchronize_session=False)
        )
    pii_purged["inbound_attachments"] = attachments_purged

    pii_purged["inbound_messages_scrubbed"] = (
        db.query(InboundMessage)
        .filter(InboundMessage.id.in_(target_message_ids))
        .update(
            {
                InboundMessage.sender_user_id: None,
                InboundMessage.sender_email: f"erased-{target.id}@erased.invalid",
                InboundMessage.sender_name: None,
            },
            synchronize_session=False,
        )
    )

    # error_log keeps `ip` (the real client IP, resolved through the proxy) and
    # an FK-less `user_id`. It was absent from the purge, from pii_purged, and
    # from the "deliberately retained" note below - i.e. not a decision, an
    # omission. Scrub in place like download_log so scan-triage counts and the
    # 5xx history survive without the person in them (audit 2026-07-30).
    from ..models.error_log import ErrorLog

    pii_purged["error_log_scrubbed"] = (
        db.query(ErrorLog)
        .filter(ErrorLog.user_id == target.id)
        .update({ErrorLog.ip: None, ErrorLog.user_id: None}, synchronize_session=False)
    )
    pii_purged["group_members"] = pii_purged_group_members

    # Secrets (v2.24.0): the ones this person SENT go entirely - content and
    # record - and they are removed from every secret sent TO them, with their
    # view log (it carries their IP). A secret nobody can read any more as a
    # result is burned.
    from . import secret as secret_svc

    pii_purged["secrets_deleted"] = secret_svc.erase_user(db, target)
    # Their secret requests go too, and every trace of them as someone asked.
    from . import secret_request as request_svc

    pii_purged["secret_requests_deleted"] = request_svc.erase_user(db, target)

    # The five log tables last: the audit pass reads the addresses `prior_emails`
    # collected off these same rows, which is what makes the email-keyed purges
    # complete (audit 2026-07-30).
    pii_purged.update(scrub_subject_logs(db, subject_id=target.id, addresses=all_emails))

    # Deliberately retained: `share_recipients` rows reference the (now
    # anonymised) user by integer FK only - no plaintext PII - so the
    # sender's recipient list stays intact. `audit_log` is the append-only
    # legal record the erasure receipt verifies against; it references the
    # user by anonymised id.

    # 4. Anonymize the row. Email pattern keeps the UNIQUE(email)
    # constraint happy for repeat erasures and makes the row debuggable.
    target.email = f"erased-{target.id}@erased.invalid"
    target.display_name = ERASED_DISPLAY_NAME
    target.password_hash = ""
    target.is_disabled = True
    target.oidc_subject = None
    # Also clear the provider binding: _user_count_for_provider counts by
    # oidc_provider_id alone, so an erased ghost would otherwise block that
    # provider's deletion forever (OIDC_PROVIDER_HAS_USERS).
    target.oidc_provider_id = None
    target.last_login_at = None
    db.flush()

    # Count from the durable record, not from this attempt's locals. The
    # documented recovery for a failed unlink is "clean the disk and retry", and
    # a retry only sees files that are still un-deleted - so everything the
    # FIRST attempt destroyed was missing from the receipt the admin hands to
    # the data subject, understating what was erased in the one document whose
    # whole purpose is to state it (audit 2026-07-30, flow-erasure-2).
    deleted_count, deleted_bytes = _erased_file_totals(db, target.id)

    audit_row = record_audit_event(
        db,
        event_type=AuditEventType.user_erased,
        actor_user_id=actor.id,
        target_type="user",
        target_id=target.id,
        metadata={
            "deleted_files": deleted_count,
            "deleted_bytes": deleted_bytes,
            "pii_purged": pii_purged,
        },
        request=request,
    )
    db.flush()
    logger.info(
        "user erased: id=%d, %d files (%d bytes) hard-deleted",
        target.id,
        deleted_count,
        deleted_bytes,
    )
    return {
        "user_id": target.id,
        "deleted_files": deleted_count,
        "deleted_bytes": deleted_bytes,
        "erased_at": utc_now().isoformat(),
        # The id of the audit row the receipt PDF is generated from. The
        # endpoint to fetch it has existed since the feature shipped and the
        # SPA had no way to name a row, so the verifiable receipt an admin
        # hands to the data subject was unreachable from the UI that performed
        # the erasure (audit 2026-07-30, flow-erasure-10).
        "audit_id": audit_row.id if audit_row is not None else None,
        # Same dict the audit row and the receipt PDF carry. Returned so a
        # caller can report what was purged without re-reading the audit log,
        # and so the residue is assertable in a test rather than only visible
        # in a metadata blob.
        "pii_purged": pii_purged,
    }


def _ids_at(db: Session, id_col, address_col, addresses: set[str]) -> list:
    """Ids of the rows whose `address_col` IS one of `addresses` (up to case).

    These columns compare under `utf8mb4_unicode_ci`, where 'ü' = 'u' and
    'ß' = 'ss', so the `IN()` alone also matched a lookalike address - another
    person, whose sign-ins, mail and mailed-in documents the erasure then
    destroyed and counted in this receipt (audit B8-03). Re-checked here, the
    `services/user_lookup` rule."""
    lowered = {a.lower() for a in addresses}
    return [
        i
        for i, address in db.query(id_col, address_col).filter(address_col.in_(addresses))
        if isinstance(address, str) and address.lower() in lowered
    ]


def email_change_history(db: Session, subject_id: int) -> set[str]:
    """Both sides of every completed email change of this person. audit_log is
    retained, so it is the only record of an address they moved away from.
    Text only: a `logs` import of a hand-edited backup can leave any JSON here."""
    found: set[str] = set()
    for (extra,) in (
        db.query(AuditLog.extra)
        .filter(
            AuditLog.event_type == AuditEventType.email_changed.value,
            AuditLog.target_id == str(subject_id),
        )
        .all()
    ):
        if isinstance(extra, dict):
            found.update(e for e in (extra.get("old_email"), extra.get("new_email")) if isinstance(e, str) and e)
    return found


def scrub_subject_logs(db: Session, *, subject_id: int, addresses: set[str]) -> dict[str, int]:
    """What an erasure does to the five log tables, for one subject: their
    sign-in attempts and bell notifications go, their download and mail rows
    lose the person, and the audit rows lose their addresses, filenames and IP.

    These are the tables a config backup's `logs` category reloads, so an import
    of one runs this again for every erased subject over the rows it put back
    (`config_backup.apply_backup`, step 7) - which is why it must stay
    idempotent. Caller commits."""
    addresses = {a for a in addresses if isinstance(a, str) and a}
    purged: dict[str, int] = {}
    # Plaintext email in the forensic login-attempt log.
    purged["login_attempts"] = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.id.in_(_ids_at(db, LoginAttempt.id, LoginAttempt.email, addresses)))
        .delete(synchronize_session=False)
    )
    # This user's own bell notifications - payloads can embed names /
    # filenames. (Notifications to OTHER users that merely reference this
    # user by then-current name are their data, not ours to delete.)
    purged["notifications"] = (
        db.query(Notification).filter(Notification.user_id == subject_id).delete(synchronize_session=False)
    )
    # Strip IP / UA from this user's download rows but KEEP the row (the
    # FK now points at the anonymised user) so the sender's "was it
    # downloaded" history survives without leaking the recipient's PII.
    purged["download_log_scrubbed"] = (
        db.query(DownloadLog)
        .filter(DownloadLog.accessed_by_user_id == subject_id)
        .update(
            {DownloadLog.ip: None, DownloadLog.ua_fingerprint_hash: None},
            synchronize_session=False,
        )
    )
    # Scrub the mail log: drop recipient PII (email + bodies/subject can embed
    # display_name / filenames) but KEEP the row so per-flow counts survive.
    # Match on user_id OR the plaintext email (invite/verify rows logged before
    # the invitee had an account carry recipient_user_id=NULL).
    mailed = _ids_at(db, EmailLog.id, EmailLog.recipient_email, addresses)
    purged["email_log_scrubbed"] = (
        db.query(EmailLog)
        .filter((EmailLog.recipient_user_id == subject_id) | EmailLog.id.in_(mailed))
        .update(
            {
                EmailLog.recipient_user_id: None,
                EmailLog.recipient_email: f"erased-{subject_id}@erased.invalid",
                EmailLog.body_text: None,
                EmailLog.body_html: None,
                EmailLog.subject: "[erased]",
                EmailLog.masked: True,
            },
            synchronize_session=False,
        )
    )
    purged["audit_log_scrubbed"] = _scrub_audit_rows(db, subject_id=subject_id, addresses=addresses)
    # The rows stay, the person's address goes: every audited action the
    # subject took carries their client IP (`audit.record_audit_event` stamps
    # it from the request), and that is the one personal datum the
    # download_log and error_log scrubs exist to remove - it was never
    # removed here. Actor rows only: a row where the subject is the TARGET
    # carries the admin's address, not theirs. `request_id` is kept; it is a
    # per-request random correlation key, not a trait of the person
    # (audit 2026-11-08).
    purged["audit_log_ip_scrubbed"] = (
        db.query(AuditLog)
        .filter(AuditLog.actor_user_id == subject_id, AuditLog.ip.isnot(None))
        .update({AuditLog.ip: None}, synchronize_session=False)
    )
    return purged


_AUDIT_TARGET_ID_WIDTH = declared_width(AuditLog.target_id)


def _scrub_audit_rows(db: Session, *, subject_id: int, addresses: set[str]) -> int:
    # audit_log rows are retained, but several event types carry the person's
    # plaintext addresses in their metadata, so "the audit log references the
    # user by anonymised id" was never true of them. /admin/audit and its CSV
    # export handed back an erased subject's real addresses indefinitely, after
    # an erasure that issued a signed receipt saying otherwise. Keep the events,
    # drop the addresses (audit 2026-07-30).
    # Driven by ADDRESS, not by event type. Enumerating the two email-change
    # events left the same person's plaintext address in `invite_created`,
    # `invite_revoked` and `email_undeliverable` - and would have missed every
    # event added afterwards, silently, because nothing ties the list to the
    # call sites that write addresses (audit #2). Matching on the addresses the
    # erasure already had to collect closes the family and stays closed.
    #
    # Each address is looked for in both forms it is stored in. `extra` is
    # serialised by json.dumps, which writes `müller` as `m\u00fcller`, so a
    # LIKE on the plain form never found a non-ASCII address; `autoescape`
    # because the backslash is MariaDB's LIKE escape. And `target_id` holds 64
    # characters: send_email files a bounce under the address cut to that.
    clipped = {a[:_AUDIT_TARGET_ID_WIDTH] for a in addresses}
    extra_text = cast(AuditLog.extra, String)
    scrubbed = 0
    seen_rows: set[int] = set()
    for addr in addresses:
        forms = {addr, json.dumps(addr)[1:-1]}
        audit_rows = (
            db.query(AuditLog)
            .filter(
                (AuditLog.target_id == addr[:_AUDIT_TARGET_ID_WIDTH])
                | or_(*(extra_text.contains(form, autoescape=True) for form in forms))
            )
            .all()
        )
        for row in audit_rows:
            if row.id in seen_rows:
                continue
            seen_rows.add(row.id)
            changed = False
            if row.target_id in clipped:
                row.target_id = "[erased]"
                changed = True
            extra = dict(row.extra or {})
            for k, v in list(extra.items()):
                if isinstance(v, str) and v in addresses:
                    extra[k] = "[erased]"
                    changed = True
            if changed:
                row.extra = extra
                scrubbed += 1
    # The email-change events keep their dedicated pass: they are keyed on the
    # user id rather than on an address, and one side of the change may be an
    # address the collection above could not have seen.
    for row in (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type.in_(
                (
                    AuditEventType.email_changed.value,
                    AuditEventType.email_change_requested.value,
                )
            ),
            AuditLog.target_id == str(subject_id),
        )
        .all()
    ):
        extra = dict(row.extra or {})
        present = [k for k in ("old_email", "new_email") if k in extra]
        if not present:
            continue
        for k in present:
            extra[k] = "[erased]"
        row.extra = extra
        if row.id not in seen_rows:
            seen_rows.add(row.id)
            scrubbed += 1
    # Filenames are PII too, and the pass above cannot reach them: it matches
    # values that ARE e-mail addresses, and a filename never is. Every tus
    # upload writes a `file_finalized` row carrying {"filename": ...} with the
    # uploader as actor, and expiry writes `file_expired` the same way - so
    # after an erasure an admin could still recover the subject's filenames
    # from /api/admin/audit-log?actor_user_id=<id> and its CSV export, which
    # the erasure's file-row scrub was specifically written to prevent.
    for row in (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type.in_(
                (
                    AuditEventType.file_finalized.value,
                    AuditEventType.file_expired.value,
                )
            ),
            AuditLog.actor_user_id == subject_id,
        )
        .all()
    ):
        extra = dict(row.extra or {})
        if "filename" not in extra:
            continue
        extra["filename"] = "[erased]"
        row.extra = extra
        if row.id not in seen_rows:
            seen_rows.add(row.id)
            scrubbed += 1
    return scrubbed


def compute_erasure_summary(db: Session, *, target: User) -> dict:
    """Pre-flight numbers shown in the admin's confirm dialog so they
    know exactly what's about to disappear before they hit the
    irreversible erase button."""
    from ..models.share import Share, ShareState
    from ..models.share_recipient import ShareRecipient

    files = (
        db.query(File)
        .filter(
            File.uploaded_by_id == target.id,
            File.state != FileState.deleted,
        )
        .all()
    )
    file_count = len(files)
    total_bytes = sum(f.size_bytes for f in files)

    # Shares this user created (will lose all of them).
    shares_created = db.query(Share).filter(Share.created_by_id == target.id).count()
    # Active shares this user is a recipient on (those rows survive but
    # the recipient label flips to "[erased]"); admin should know.
    shares_received = (
        db.query(Share)
        .join(ShareRecipient, ShareRecipient.share_id == Share.id)
        .filter(
            ShareRecipient.recipient_user_id == target.id,
            Share.state.in_([ShareState.active, ShareState.expired, ShareState.revoked]),
        )
        .count()
    )
    from ..models.secret import Secret

    secrets_sent = db.query(Secret).filter(Secret.created_by_id == target.id).count()
    return {
        "user_id": target.id,
        "display_name": target.display_name,
        "email": target.email,
        "role": target.role.value,
        "is_already_erased": is_erased(target),
        "files_to_delete": file_count,
        "bytes_to_delete": total_bytes,
        "shares_created": shares_created,
        "shares_received_to_anonymize": shares_received,
        "secrets_to_delete": secrets_sent,
    }


def generate_receipt_pdf(audit_event, *, locale: str = "en", app_name: str | None = None) -> bytes:
    """Build a one-page PDF receipt for an erasure event. Used as a
    verifiable artifact the admin can hand back to the erased user.

    Written in `locale` (the language of the admin who downloads it) and under
    the instance's name: it is the one document that may end up in front of an
    authority, and it was English for everyone (F-038).

    Dependencies on `reportlab` are kept inside this function so the
    module imports cheaply at startup."""
    from io import BytesIO
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Flowable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from ..config import settings as app_settings
    from . import phrases

    name = app_name or app_settings.APP_NAME

    def say(key: str) -> str:
        return phrases.text(locale, f"receipt.{key}", app_name=name)

    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
        title=say("doc_title"),
    )
    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    body_style = styles["BodyText"]

    extra = audit_event.extra or {}
    target_id = audit_event.target_id or "?"
    actor_id = audit_event.actor_user_id
    when = audit_event.created_at.strftime("%Y-%m-%d %H:%M:%S UTC") if audit_event.created_at else "?"

    body: list[Flowable] = []
    # A Paragraph reads markup: the instance's name is an admin's free text.
    body.append(Paragraph(escape(say("title")), title_style))
    body.append(Spacer(1, 4 * mm))
    body.append(Paragraph(escape(say("intro")), body_style))
    body.append(Spacer(1, 6 * mm))

    rows = [
        [say("event_id"), str(audit_event.id)],
        [say("user_id"), str(target_id)],
        [say("performed_by"), str(actor_id) if actor_id else say("system")],
        [say("when"), when],
        [say("request_id"), str(audit_event.request_id or say("none"))],
        [say("files"), str(extra.get("deleted_files", "0"))],
        [say("bytes"), str(extra.get("deleted_bytes", "0"))],
    ]
    table = Table(rows, colWidths=[60 * mm, 110 * mm])
    table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 10),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.lightgrey),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    body.append(table)
    body.append(Spacer(1, 8 * mm))
    body.append(Paragraph(f"<i>{escape(say('note'))}</i>", body_style))
    doc.build(body)
    return buf.getvalue()
