"""Mail log - record every outbound email (v1.11.0).

Single funnel for the `email_log` table. Every send path calls one of:

- ``record_queued()`` - the notification dispatcher creates a queued row and
  threads its id into the ARQ job; the worker ``finalize()``s it.
- ``finalize()`` - the worker UPDATEs the queued row to its terminal status
  (sent/failed/error). **One row per email** - retries bump ``attempts``.
- ``record_direct()`` - single-shot create+finalize for the synchronous direct
  senders, the admin test-send, and the dev logs-fallback.

Bodies are stored with one-time auth-link tokens **masked at rest** so the log
can never be used to take over an account and a short-lived token doesn't
outlive its TTL in a browsable log. Masking fails **closed**. A log-write
failure must never break the actual send - every public helper swallows and
logs its own errors.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy.orm import Session

from ..config import settings
from ..models.audit_log import AuditEventType, AuditLog
from ..models.email_log import EmailLog, EmailStatus, EmailVia
from ..utils.columns import declared_width
from .audit import record_audit_event

logger = logging.getLogger("fileheron.mail_log")

_SUBJECT_MAX = declared_width(EmailLog.__table__.c.subject)
_ERROR_CLASS_MAX = declared_width(EmailLog.__table__.c.error_class)
_ERROR_MESSAGE_MAX = declared_width(EmailLog.__table__.c.error_message)
_AUDIT_TARGET_ID_MAX = declared_width(AuditLog.__table__.c.target_id)

# `error_class` of a mail whose `send_email_job` never reached the queue.
ENQUEUE_FAILED = "EnqueueFailed"

# Token segment of the one-time auth links built in services/email.py:
#   {site}/reset-password/{token}, /verify-email/{token}, /register/{token},
#   /confirm-email-change/{token}, /cancel-email-change/{token}
# plus a share's public link, {site}{PUBLIC_LINK_BASE_PATH}/{token}, mailed to a
# recipient with no account (services/external_recipients.py). That token is a
# bearer credential for the share's bytes, so it is masked like the others. The
# path comes from the SAME constant the link builder reads, never a literal `/d/`,
# so the two cannot drift apart and leave live tokens in the log.
# And a secret's link, {site}{SECRET_LINK_BASE_PATH}#{token} (services/secret.py):
# the token is in the FRAGMENT there, so it is matched after `#`, not `/`. It IS
# the secret for whoever opens it. A secret REQUEST's answer link,
# {site}{REQUEST_LINK_BASE_PATH}#{token} (services/secret_request.py), likewise:
# whoever holds it answers in the requester's name.
_AUTH_LINK_RE = re.compile(
    r"(/(?:reset-password|verify-email|register|confirm-email-change"
    r"|cancel-email-change|"
    + re.escape(settings.PUBLIC_LINK_BASE_PATH.strip("/"))
    + r")/|"
    + re.escape(settings.SECRET_LINK_BASE_PATH)
    + r"#|"
    + re.escape(settings.REQUEST_LINK_BASE_PATH)
    + r"#)([A-Za-z0-9._~\-]+)"
)
_REDACTED = r"\1<redacted>"

# The long-lived manage-notifications / unsubscribe footer token added to every
# notification email. Lower sensitivity than the auth links above (it only
# governs notification prefs), but it must still not sit in plaintext in the
# browsable mail log (audit L9/L28). Masked separately so it does NOT disable
# resend the way an account-takeover token does.
_FOOTER_LINK_RE = re.compile(r"(/manage-notifications/)([A-Za-z0-9._~\-]+)")
_REDACTED_MARKER = "<redacted>"
# The redacted form, for putting a live token back on resend.
_FOOTER_REDACTED_RE = re.compile(r"(/manage-notifications/)<redacted>")

# Categories whose emails always carry a one-time token - RESEND is hard-disabled
# on these even if a future template tweak moves the token out of regex reach.
_AUTH_LINK_CATEGORIES = {
    "reset_password",
    "password_reset",
    "verify",
    "invite",
    "lockout_warning",
    "email_change_confirm",
    "email_change_verify_old",
    "email_change_alert",
    "share_link_external",
    "secret_link_external",
    "secret_request_external",
}

_BODY_UNAVAILABLE = "[body unavailable: masking error]"


def mask_sensitive(text: str | None) -> tuple[str | None, bool]:
    """Redact one-time auth-link tokens. Returns ``(text, did_redact)``.

    Fails **closed**: on any error, drop the body to a placeholder and mark it
    redacted - never return a body that might still contain a live token."""
    if text is None:
        return None, False
    try:
        new, n = _AUTH_LINK_RE.subn(_REDACTED, text)
        return new, n > 0
    except Exception:
        logger.exception("mail_log: masking failed; dropping body")
        return _BODY_UNAVAILABLE, True


def mask_bodies(
    text_body: str | None, html_body: str | None, category: str | None
) -> tuple[str | None, str | None, bool]:
    """Mask both bodies. ``masked`` is true when either was redacted OR the
    category is a known token-bearing one (so resend stays disabled regardless)."""
    t, t_red = mask_sensitive(text_body)
    h, h_red = mask_sensitive(html_body)
    # Redact the manage-notifications footer token too (low sensitivity -> does
    # not flip `masked`/disable resend; audit L9/L28).
    t = _mask_footer(t)
    h = _mask_footer(h)
    masked = t_red or h_red or (category in _AUTH_LINK_CATEGORIES)
    return t, h, masked


def _mask_subject(subject: str) -> tuple[str, bool]:
    """The subject through the same fail-closed mask as the bodies, then clipped.
    It is listed, searched and exported; an override subject could carry a live
    one-time link until the template editor refused it there (audit 2026-12-06)."""
    s, redacted = mask_sensitive(subject)
    return (s or "")[:_SUBJECT_MAX], redacted


def _mask_footer(text: str | None) -> str | None:
    if not text:
        return text
    try:
        return _FOOTER_LINK_RE.sub(_REDACTED, text)
    except Exception:
        return text


def remint_footer(text: str | None, *, user_id: int | None) -> str | None:
    """Replace a redacted manage-notifications link with a freshly issued one.

    Resend is deliberately allowed for footer-redacted rows - the footer token
    only governs notification preferences. But it re-sent the STORED body, so
    the recipient received a mail whose "Manage subscriptions" link pointed at
    `/manage-notifications/<redacted>` - a dead link presented as a working one
    (audit 2026-07-30). If we cannot mint a replacement (no known recipient),
    drop the anchor's href rather than ship the placeholder.
    """
    if not text or _REDACTED_MARKER not in text:
        return text
    if user_id is None:
        return _FOOTER_REDACTED_RE.sub(r"\1", text)
    try:
        from . import unsubscribe_token

        token = unsubscribe_token.issue(user_id)
    except Exception:
        logger.exception("mail_log: could not re-mint manage link")
        return _FOOTER_REDACTED_RE.sub(r"\1", text)
    return _FOOTER_REDACTED_RE.sub(lambda m: f"{m.group(1)}{token}", text)


def record_queued(
    db: Session,
    *,
    recipient_email: str,
    recipient_user_id: int | None,
    category: str | None,
    template_slug: str | None,
    subject: str,
    text_body: str | None,
    html_body: str | None,
) -> int | None:
    """Insert a ``queued`` row for the notification path. Returns its id
    (threaded into the ARQ job so the worker can finalize it), or None on
    failure (the email still sends)."""
    try:
        t, h, masked = mask_bodies(text_body, html_body, category)
        s, s_masked = _mask_subject(subject)
        row = EmailLog(
            recipient_email=recipient_email,
            recipient_user_id=recipient_user_id,
            category=category,
            template_slug=template_slug,
            via=EmailVia.queued,
            status=EmailStatus.queued,
            subject=s,
            body_text=t,
            body_html=h,
            masked=masked or s_masked,
            attempts=0,
        )
        db.add(row)
        db.flush()
        return row.id
    except Exception:
        logger.exception("mail_log.record_queued failed for %s", recipient_email)
        return None


def finalize(
    db: Session,
    *,
    email_log_id: int,
    status: EmailStatus,
    attempt: int,
    via: EmailVia | None = None,
    smtp_code: int | None = None,
    error_class: str | None = None,
    error_message: str | None = None,
) -> None:
    """UPDATE the queued row to its in-flight / terminal status. A missing row
    is logged and skipped (handles the enqueue-then-rollback orphan). One row
    per email - ``attempts`` only ever climbs."""
    try:
        row = db.get(EmailLog, email_log_id)
        if row is None:
            logger.info("mail_log.finalize: row %s gone; skipping", email_log_id)
            return
        row.status = status
        row.attempts = max(row.attempts or 0, attempt)
        if via is not None:
            row.via = via
        if smtp_code is not None:
            row.smtp_code = smtp_code
        if error_class is not None:
            row.error_class = error_class[:_ERROR_CLASS_MAX]
        if error_message is not None:
            row.error_message = error_message[:_ERROR_MESSAGE_MAX]
        db.flush()
    except Exception:
        logger.exception("mail_log.finalize failed for row %s", email_log_id)


def record_direct(
    db: Session,
    *,
    recipient_email: str,
    recipient_user_id: int | None,
    category: str | None,
    template_slug: str | None,
    via: EmailVia,
    subject: str,
    text_body: str | None,
    html_body: str | None,
    status: EmailStatus,
    smtp_code: int | None = None,
    error_class: str | None = None,
    error_message: str | None = None,
) -> int | None:
    """Single-shot create+finalize for the non-queued paths (direct senders,
    admin test-send, dev logs-fallback)."""
    try:
        t, h, masked = mask_bodies(text_body, html_body, category)
        s, s_masked = _mask_subject(subject)
        row = EmailLog(
            recipient_email=recipient_email,
            recipient_user_id=recipient_user_id,
            category=category,
            template_slug=template_slug,
            via=via,
            status=status,
            subject=s,
            body_text=t,
            body_html=h,
            masked=masked or s_masked,
            attempts=0 if via == EmailVia.dev_fallback else 1,
            smtp_code=smtp_code,
            error_class=error_class[:_ERROR_CLASS_MAX] if error_class else None,
            error_message=error_message[:_ERROR_MESSAGE_MAX] if error_message else None,
        )
        db.add(row)
        db.flush()
        return row.id
    except Exception:
        logger.exception("mail_log.record_direct failed for %s", recipient_email)
        return None


def audit_undeliverable(db: Session, *, to: str, subject: str, smtp_code: int | None, message: str) -> None:
    """The `email_undeliverable` audit row: ops_check's smtp_failing alert and
    the system page's 24 h counter count only these. Caller commits."""
    record_audit_event(
        db,
        event_type=AuditEventType.email_undeliverable,
        actor_user_id=None,
        target_type="email",
        # audit_log.target_id is VARCHAR(64) and a recipient address runs to
        # 254. MariaDB rejects the row outright, so a bounce to a long address
        # was never audited at all and ops_check never told an admin their mail
        # to that person was dead. The full address rides in the JSON metadata,
        # which has no bound.
        target_id=to[:_AUDIT_TARGET_ID_MAX],
        metadata={
            "to": to,
            "subject": subject[:120],
            "smtp_code": smtp_code,
            "smtp_message": (message or "")[:300],
        },
    )


def fail_unqueued(db: Session, mails: list[dict], exc: BaseException) -> None:
    """Record `send_email_job`s (their kwargs) whose push to the queue failed.
    Caller commits.

    Only the worker moves a row out of `queued`, so a push that failed - Valkey
    restarting or unreachable as the producer committed - left the row `queued`
    forever and nothing said the mail never went: for a share's or a secret's
    outside recipient, a link nobody can resend from the log (audit 2026-12-06,
    B4-04). Each row becomes `error` / `EnqueueFailed` and each mail an
    `email_undeliverable` audit row, so ops_check alerts within the hour. A row
    the worker already touched (its push landed before the batch failed) is the
    worker's to finish."""
    message = f"{type(exc).__name__}: {exc}"
    ids = [m["email_log_id"] for m in mails if m.get("email_log_id") is not None]
    if ids:
        db.query(EmailLog).filter(
            EmailLog.id.in_(ids), EmailLog.status == EmailStatus.queued, EmailLog.attempts == 0
        ).update(
            {
                EmailLog.status: EmailStatus.error,
                EmailLog.error_class: ENQUEUE_FAILED,
                EmailLog.error_message: message[:_ERROR_MESSAGE_MAX],
            }
        )
    for m in mails:
        audit_undeliverable(db, to=m.get("to") or "", subject=m.get("subject") or "", smtp_code=None, message=message)
