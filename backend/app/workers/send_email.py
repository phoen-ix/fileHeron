"""ARQ worker - send a pre-rendered email.

The notification dispatcher renders subject + text + html on the
producing side (where the user's locale and the template payload are
trivially available) and enqueues only the rendered strings. The worker
just talks SMTP.

Retry policy: ARQ's `Retry` exception with `defer` lets us back off
gracefully. We retry up to `_MAX_TRIES` times on transient SMTP errors
(connection refused, 4xx codes); on the final attempt - and on a permanent 5xx -
the worker finalizes the mail-log row as `failed` + audits `email_undeliverable`
so it never lingers `queued`.
"""

from __future__ import annotations

import logging

from aiosmtplib.errors import (
    SMTPConnectError,
    SMTPRecipientsRefused,
    SMTPResponseException,
    SMTPServerDisconnected,
    SMTPTimeoutError,
)
from arq import Retry

from ..database import SessionLocal
from ..models.email_log import EmailLog, EmailStatus, EmailVia
from ..services import mail_log
from ..services.email import resolve_smtp_config
from ..utils.emailing import NOT_CONFIGURED_ERROR_CLASS, NOT_CONFIGURED_MESSAGE, Delivery, send_email

logger = logging.getLogger("fileheron.workers.send_email")

_TRANSIENT_ERRORS = (
    SMTPConnectError,
    SMTPServerDisconnected,
    SMTPTimeoutError,
    OSError,  # network blip
)

# How long to wait before each retry of a transient failure. Long enough to
# outlast an ordinary outage: the schedule was 1 s, 5 s, 30 s, 30 s - giving up
# 2 min 47 s after the first try once the 20 s connect timeouts are counted - and
# on 2026-10-07 20:14 UTC the reference host lost its network for 3-5 minutes:
# every mail sent in that window failed for good, while SMTP answered again by
# 20:19. These waits add up to about 1 h 51 min. The relay queues for days after
# it accepts a mail; this only has to survive the relay being out of reach.
_RETRY_DEFERS_SEC = (10, 60, 300, 900, 1800, 3600)

# One try per wait plus the first. Registered WITH the job in workers/worker.py
# (`func(send_email_job, max_tries=...)`), so arq and this module read the same
# number: after the last try arq abandons the job WITHOUT calling the function
# again, so the worker itself must finalize the row on that try - otherwise it
# sits `queued` forever (the mail-log's terminal-status contract). It used to be
# a "keep in sync with WorkerSettings.max_tries" comment.
SEND_EMAIL_MAX_TRIES = len(_RETRY_DEFERS_SEC) + 1
_MAX_TRIES = SEND_EMAIL_MAX_TRIES


def _defer_for(attempt: int) -> int:
    """Seconds to wait after failed try number `attempt` (1-based)."""
    return _RETRY_DEFERS_SEC[min(attempt - 1, len(_RETRY_DEFERS_SEC) - 1)]


def _recipient_refusal_detail(exc: SMTPRecipientsRefused) -> tuple[int | None, str]:
    """Pull an SMTP code + message out of a plural recipient refusal.

    `.recipients` is a list of SMTPRecipientRefused (singular), each of which
    DOES carry `.code`/`.message`. Guarded because the list can be empty, and an
    IndexError here would drop the row into the generic handler - reintroducing
    exactly the silence this exists to end.
    """
    refusals = getattr(exc, "recipients", None) or []
    first = refusals[0] if refusals else None
    code = getattr(first, "code", None)
    message = getattr(first, "message", None) or str(exc)
    return code, message


def _record_undeliverable_audit(to: str, subject: str, smtp_code: int | None, message: str) -> None:
    """Audit an undeliverable email so ops_check surfaces it. Best-effort; never
    lets the audit write swallow the worker's outcome."""
    try:
        audit_db = SessionLocal()
        try:
            mail_log.audit_undeliverable(audit_db, to=to, subject=subject, smtp_code=smtp_code, message=message)
            audit_db.commit()
        finally:
            audit_db.close()
    except Exception:
        logger.exception("could not record email_undeliverable audit event for %s", to)


def _fail_if_last_attempt(
    *,
    email_log_id: int | None,
    attempt: int,
    to: str,
    subject: str,
    smtp_code: int | None,
    error_class: str,
    error_message: str,
) -> bool:
    """On the final retry, finalize the row as `failed` + audit undeliverable so it
    doesn't linger `queued`. Returns True if this was the last attempt (caller then
    returns instead of raising Retry)."""
    if attempt < _MAX_TRIES:
        return False
    logger.error("giving up sending to %s after %d attempts: %s", to, attempt, error_message)
    _record_undeliverable_audit(to, subject, smtp_code, error_message)
    _finalize_log(
        email_log_id,
        EmailStatus.failed,
        attempt,
        smtp_code=smtp_code,
        error_class=error_class,
        error_message=error_message,
    )
    return True


def _finalize_log(
    email_log_id: int | None,
    status: EmailStatus,
    attempt: int,
    *,
    via: EmailVia | None = None,
    smtp_code: int | None = None,
    error_class: str | None = None,
    error_message: str | None = None,
) -> None:
    """Best-effort UPDATE of the pre-created mail-log row. No-op when the
    job carries no email_log_id (e.g. an admin resend, or a job enqueued
    before this feature shipped)."""
    if email_log_id is None:
        return
    log_db = SessionLocal()
    try:
        mail_log.finalize(
            log_db,
            email_log_id=email_log_id,
            status=status,
            attempt=attempt,
            via=via,
            smtp_code=smtp_code,
            error_class=error_class,
            error_message=error_message,
        )
        log_db.commit()
    except Exception:
        logger.exception("could not finalize email_log row %s", email_log_id)
    finally:
        log_db.close()


def _already_sent(email_log_id: int | None) -> bool:
    """Whether this job's mail-log row is already marked `sent`.

    ARQ is at-least-once and this job may run `SEND_EMAIL_MAX_TRIES` times, so a job can be
    redelivered after its work completed. This one SENDS AN EMAIL before it
    records anything, so a redelivery re-sent it - and the in-app updater
    restarts the worker on every update, which is exactly the window that
    produces a redelivery of a job whose SMTP call already succeeded.

    Best-effort and deliberately a READ, not a claim: expressing "in flight"
    would need a new `EmailStatus` member and therefore a migration. This closes
    the case where the row was finalized and the job was redelivered anyway.

    The residual it CANNOT close: a crash strictly between the SMTP server
    accepting the message and `_finalize_log` committing. Nothing short of a
    transactional outbox closes that, and at-least-once delivery is inherent to
    SMTP regardless - a duplicate email is the failure mode this ordering is
    chosen for, over a mail that is silently never sent.
    """
    if email_log_id is None:
        return False
    db = SessionLocal()
    try:
        row = db.query(EmailLog).filter(EmailLog.id == email_log_id).one_or_none()
        return row is not None and row.status == EmailStatus.sent
    except Exception:
        logger.exception("could not read email_log row %s; sending anyway", email_log_id)
        return False
    finally:
        db.close()


def _outcome(email_log_id: int | None, status: str, code: int | None = None) -> dict:
    """What the job returns: the mail-log row and how it ended, nothing of the
    mail itself.

    arq prints a job's return value in the worker's log, so the `to` and
    `subject` this used to carry put every recipient's address into container
    stdout - outside the mail log's masking and outside what an erasure can
    reach. The row id finds the same mail in `email_log`."""
    out: dict = {"email_log_id": email_log_id, "status": status}
    if code is not None:
        out["code"] = code
    return out


async def send_email_job(
    ctx,
    *,
    to: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    email_log_id: int | None = None,
    list_unsubscribe: str | None = None,
) -> dict:
    """Worker entry point. Returns `_outcome`: the mail-log row id and a status.

    Resolves SMTP config per-job so admin-saved settings take effect
    on the next send without a worker restart. When ``email_log_id`` is
    supplied (the notification + resend paths), finalizes that mail-log
    row to the delivery outcome - one row per email, ``attempts`` climbs.

    ``list_unsubscribe`` (when set) becomes the RFC 8058 one-click
    unsubscribe header pair on the outgoing message.
    """
    if _already_sent(email_log_id):
        logger.info(
            "send_email_job: email_log %s is already sent; skipping redelivery",
            email_log_id,
        )
        return _outcome(email_log_id, "already_sent")

    db = SessionLocal()
    try:
        cfg = resolve_smtp_config(db)
    finally:
        db.close()
    try:
        delivery = await send_email(
            cfg=cfg,
            to=to,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            list_unsubscribe=list_unsubscribe,
        )
        if delivery is Delivery.not_configured:
            # Production with no mail server: nothing left, and the log says
            # so. It said "sent" (as the dev printout does), so a fresh
            # install's first invitation looked delivered. Not a retry and not
            # an `email_undeliverable` audit: nothing is wrong with the
            # address, and the Overview carries the one notice that mail is
            # not set up.
            _finalize_log(
                email_log_id,
                EmailStatus.failed,
                ctx.get("job_try", 1),
                error_class=NOT_CONFIGURED_ERROR_CLASS,
                error_message=NOT_CONFIGURED_MESSAGE,
            )
            return _outcome(email_log_id, "failed")
        # Outside production `send_email` prints the mail instead of sending
        # it - surface that distinctly in the mail log.
        _finalize_log(
            email_log_id,
            EmailStatus.sent,
            ctx.get("job_try", 1),
            via=EmailVia.dev_fallback if delivery is Delivery.printed else None,
        )
        return _outcome(email_log_id, "sent")
    except _TRANSIENT_ERRORS as e:
        attempt = ctx.get("job_try", 1)
        if _fail_if_last_attempt(
            email_log_id=email_log_id,
            attempt=attempt,
            to=to,
            subject=subject,
            smtp_code=None,
            error_class=type(e).__name__,
            error_message=str(e),
        ):
            return _outcome(email_log_id, "failed")
        defer = _defer_for(attempt)
        logger.warning(
            "transient SMTP error sending to %s (attempt %d/%d): %s - retrying in %ds",
            to,
            attempt,
            _MAX_TRIES,
            e,
            defer,
        )
        # Stay queued; record the in-flight attempt so a stuck row is visible.
        _finalize_log(
            email_log_id,
            EmailStatus.queued,
            attempt,
            error_class=type(e).__name__,
            error_message=str(e),
        )
        raise Retry(defer=defer) from e
    except SMTPResponseException as e:
        # 4xx is technically transient; 5xx permanent. Treat 4xx like the
        # transient block above; 5xx → log and give up (return success
        # so ARQ doesn't keep retrying - the job's outcome is "we tried").
        if 400 <= e.code < 500:
            attempt = ctx.get("job_try", 1)
            if _fail_if_last_attempt(
                email_log_id=email_log_id,
                attempt=attempt,
                to=to,
                subject=subject,
                smtp_code=e.code,
                error_class=type(e).__name__,
                error_message=e.message,
            ):
                return _outcome(email_log_id, "failed", e.code)
            defer = _defer_for(attempt)
            logger.warning(
                "SMTP 4xx (%s) sending to %s (attempt %d/%d): %s - retrying in %ds",
                e.code,
                to,
                attempt,
                _MAX_TRIES,
                e.message,
                defer,
            )
            _finalize_log(
                email_log_id,
                EmailStatus.queued,
                attempt,
                smtp_code=e.code,
                error_class=type(e).__name__,
                error_message=e.message,
            )
            raise Retry(defer=defer) from e
        logger.error(  # noqa: TRY400 - a refused recipient is an expected outcome, not a bug - no traceback
            "permanent SMTP failure (%s) sending to %s: %s - giving up",
            e.code,
            to,
            e.message,
        )
        # Audit the undeliverable so ops_check (hourly) surfaces it to admins.
        _record_undeliverable_audit(to, subject, e.code, e.message or "")
        _finalize_log(
            email_log_id,
            EmailStatus.failed,
            ctx.get("job_try", 1),
            smtp_code=e.code,
            error_class=type(e).__name__,
            error_message=e.message,
        )
        return _outcome(email_log_id, "failed", e.code)
    except SMTPRecipientsRefused as e:
        # A hard bounce, and NOT an SMTPResponseException - SMTPRecipientsRefused
        # subclasses SMTPException and carries `.recipients`, not `.code`, so it
        # fell through to the generic handler below: status `error`, smtp_code
        # NULL, no audit row. ops_check's smtp_failing alert and the
        # email_undeliverable_24h counter both count ONLY those audit rows, so
        # the commonest bounce shape was invisible to both.
        #
        # utils/emailing.py always sets a single To, so one refused recipient IS
        # all recipients, which is precisely when aiosmtplib raises the plural.
        # In other words this is the normal path for a rejected address, not an
        # exotic one.
        code, message = _recipient_refusal_detail(e)
        logger.error(  # noqa: TRY400 - same: the normal path for a rejected address
            "permanent SMTP failure (%s) sending to %s: %s - giving up", code, to, message
        )
        _record_undeliverable_audit(to, subject, code, message)
        _finalize_log(
            email_log_id,
            EmailStatus.failed,
            ctx.get("job_try", 1),
            smtp_code=code,
            error_class=type(e).__name__,
            error_message=message,
        )
        return _outcome(email_log_id, "failed", code)
    except Exception as e:
        logger.exception("unexpected error sending email to %s", to)
        _finalize_log(
            email_log_id,
            EmailStatus.error,
            ctx.get("job_try", 1),
            error_class=type(e).__name__,
            error_message=str(e),
        )
        return _outcome(email_log_id, "error")
