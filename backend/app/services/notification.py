"""Notification dispatch - single funnel for every user-visible event.

Every callsite (share creation, password reset, public-link download,
…) calls `dispatch(db, user, category, payload)`. This:

1. Inserts a row into `notifications` for the in-app bell. The row is
   always written regardless of email channel choice, so we have
   history even when the user has opted out of email for that category.
2. Reads the user's `user_notification_preferences` row for this
   category - defaulting to `both` when no row exists. If the channel
   includes email, renders the template via `services/email.py` and
   enqueues the `send_email_job` task.

Failures in either step are logged but don't propagate - a missing
notification should never fail the original action (creating a share,
resetting a password, …).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ..models.notification import Notification, NotificationCategory
from ..models.user import User
from ..models.user_notification_preference import NotificationChannel
from . import email as email_svc
from . import job_queue, phrases

logger = logging.getLogger("fileheron.notification")

# Default channel for a category when the user has no preference row.
# Conservative-on-noise (`email`-only for ones that double-send via
# other surfaces) and `both` for the rest.
_DEFAULT_CHANNEL: dict[NotificationCategory, NotificationChannel] = {
    NotificationCategory.share_created: NotificationChannel.both,
    NotificationCategory.share_files_added: NotificationChannel.both,
    NotificationCategory.share_expiring: NotificationChannel.both,
    NotificationCategory.share_pending_approval: NotificationChannel.both,
    NotificationCategory.share_approved: NotificationChannel.both,
    NotificationCategory.share_rejected: NotificationChannel.both,
    NotificationCategory.public_link_downloaded: NotificationChannel.email,
    NotificationCategory.account_created: NotificationChannel.email,
    NotificationCategory.reset_password: NotificationChannel.email,
    NotificationCategory.login_alert: NotificationChannel.email,
    # Security notice - surface an SSO auto-link on both channels so an
    # unauthorised link is hard to miss.
    NotificationCategory.oidc_linked: NotificationChannel.both,
    NotificationCategory.file_quarantined: NotificationChannel.both,
    NotificationCategory.file_quarantine_released: NotificationChannel.both,
    NotificationCategory.file_quarantine_purged: NotificationChannel.both,
    # Session-cap eviction: in_app only by default (informational; the user
    # can re-login any time). Users can opt into email via preferences.
    NotificationCategory.session_evicted: NotificationChannel.in_app,
    # Ops alerts are chosen PER REASON (admin_alerts.OPS_REASONS: an alarm is
    # mailed, a routine notice rings the bell). This is only what a reason
    # nobody registered falls back to, and an alarm nobody registered is
    # still an alarm. It was `in_app` for all of them until 2026-11-21: a
    # failed antivirus scan would have been a dot on a bell nobody watched.
    NotificationCategory.ops_alert: NotificationChannel.both,
    # New-release detected. Default `both` so admins get the email even
    # without opening the app; dedup at the call site means at most one
    # notification per detected version transition.
    NotificationCategory.release_available: NotificationChannel.both,
    # Inbound mail: in-app only (no stored admin plaintext email); the
    # `imap.notify_mode` setting decides whether it fires at all.
    NotificationCategory.inbound_message: NotificationChannel.in_app,
    # Server error: `both` so admins get the email by default. The cooldown +
    # hourly cap in services/error_alert.py already throttle, so this can't
    # mailstorm; admins can opt down to in_app via their preferences.
    NotificationCategory.server_error: NotificationChannel.both,
    # Secrets: a recipient must learn a secret is waiting, and the sender opted
    # into the view/end notices per secret, so both channels by default.
    NotificationCategory.secret_received: NotificationChannel.both,
    NotificationCategory.secret_viewed: NotificationChannel.both,
    NotificationCategory.secret_ended: NotificationChannel.both,
    NotificationCategory.secret_requested: NotificationChannel.both,
    NotificationCategory.secret_request_update: NotificationChannel.both,
}


def _channel_for(
    db: Session, user_id: int, category: NotificationCategory, payload: dict[str, Any]
) -> NotificationChannel:
    # Delegated to the shared prefs layer so locked (security) categories
    # always resolve to their default channel regardless of any stored row,
    # and a category chosen per topic (an ops alert's reason) is looked up by it.
    # Lazy import: notification_prefs imports _DEFAULT_CHANNEL from here.
    from . import notification_prefs

    return notification_prefs.effective_channel(
        db, user_id, category, topic=notification_prefs.topic_of(category, payload)
    )


def _wants_email(channel: NotificationChannel) -> bool:
    return channel in (NotificationChannel.email, NotificationChannel.both)


def _wants_in_app(channel: NotificationChannel) -> bool:
    return channel in (NotificationChannel.in_app, NotificationChannel.both)


def _json_safe(value: Any) -> Any:
    """Convert datetimes to ISO strings so the payload survives the JSON
    column. Original payload (with datetime instances) is what we pass
    to email rendering - Jinja's dt_locale filter wants datetimes."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    return value


def _batch_after_commit(db: Session, key: str, item: Any, flush: Callable[[list], None]) -> None:
    """Hold `item` until this session commits, then hand the whole batch to
    `flush` once - one Redis connection per commit, whatever the fan-out.

    The batch lives on `db.info[key]`; the first item registers the single
    after-commit flush and the matching after-rollback discard, later items
    only append."""
    from ..database import run_after_commit, run_after_rollback

    pending = db.info.get(key)
    if pending is None:
        pending = []
        db.info[key] = pending

        def _flush() -> None:
            # `pop`, not read-then-clear: the hook fires once per commit, and a
            # second dispatch on the same session after that must start a fresh
            # batch rather than re-send this one.
            batch = db.info.pop(key, [])
            if batch:
                flush(batch)

        run_after_commit(db, _flush)
        # A rollback drops the flush thunk but knows nothing about the batch it
        # was going to send. Left behind, that batch would be silently adopted
        # by the NEXT dispatch on this session - which finds a non-None
        # `pending`, registers no thunk of its own, and so sends the
        # rolled-back items on the next commit or never sends its own.
        run_after_rollback(db, lambda: db.info.pop(key, None))
    pending.append(item)


_PENDING_EMAIL_JOBS_KEY = "_fh_pending_email_jobs"
_PENDING_SSE_EVENTS_KEY = "_fh_pending_sse_events"


def queue_email_job(db: Session, kwargs: dict) -> None:
    """Hold a `send_email_job` until this session commits, and push the whole
    batch over ONE Redis connection when it does.

    Registering a separate after-commit thunk per recipient meant a share to
    twenty people built twenty event loops and twenty ARQ pools, serially, on
    the request thread while the sender waited for the response (audit
    2026-07-30, dos-15).

    Deliberately still per-recipient before this point: the render, the
    notification row and the mail-log row stay inline. Moving those behind the
    queue would change bell latency and would mean a Redis outage produced no
    rows at all, instead of rows that say the mail never went
    (`job_queue._record_lost_mail`)."""
    _batch_after_commit(
        db,
        _PENDING_EMAIL_JOBS_KEY,
        kwargs,
        lambda batch: job_queue.enqueue_many([("send_email_job", (), kw) for kw in batch]),
    )


def _queue_sse_event(db: Session, user_id: int, event: dict) -> None:
    """The bell's live push, batched the same way: published after the commit
    (firing pre-commit would ping the bell for a row a rollback then discards,
    audit M8) and for the whole fan-out over one connection - it was one
    publish, connection and (from a sync route) event loop per recipient."""
    from . import sse as sse_svc

    _batch_after_commit(
        db,
        _PENDING_SSE_EVENTS_KEY,
        (user_id, event),
        lambda batch: sse_svc.publish_many_sync(batch),
    )


def dispatch(
    db: Session,
    *,
    user: User,
    category: NotificationCategory,
    payload: dict[str, Any],
    link_url: str | None = None,
    template_slug: str | None = None,
    email_to: str | None = None,
) -> Notification | None:
    """Record + (maybe) send.

    `template_slug` defaults to the category value, which matches the
    file naming convention `{slug}.{txt|html}.j2`. Override only when a
    category fans out to multiple emails (rare).

    `email_to` is the plaintext recipient address. Callers pass it
    explicitly; the dispatcher doesn't auto-derive it from
    `user.email` because some callers (e.g. invite consume) have a
    freshly-supplied address that hasn't landed in `users.email`
    yet. The pre-`202605031600_email_plaintext` design stored only a
    masked hint and required callers to carry the plaintext through -
    the column-and-hint setup is gone but the `email_to` parameter
    shape stuck around.

    Caller commits."""
    if user.is_disabled:
        logger.info(
            "notification.dispatch: skipping disabled user %d (%s)",
            user.id,
            category.value,
        )
        return None

    channel = _channel_for(db, user.id, category, payload)

    # What the code worded itself ("3 files (ZIP)", an alert's sentence) is
    # worded for THIS reader before the row is kept: the bell shows a row's
    # values as they are, and one alert goes to admins of several languages.
    if payload.get(phrases.RECIPES):
        from . import site as site_svc

        payload = phrases.localize(payload, email_svc.reader_locale(db, user), tz=site_svc.get_site_timezone(db))

    notif: Notification | None = None
    # Always write an in-app row when the channel is email-only too; the bell
    # becomes a permanent log of what was emailed. Only the explicit `off`
    # choice suppresses persistence.
    if (_wants_in_app(channel) or channel == NotificationChannel.email) and channel != NotificationChannel.off:
        notif = Notification(
            user_id=user.id,
            category=category,
            payload_json=_json_safe(payload),
            link_url=link_url,
        )
        db.add(notif)
        db.flush()

        # Push live to SSE listeners (the bell) AFTER the caller commits - the
        # in-app row is the durable record; SSE is real-time UX only, and firing
        # it pre-commit would ping the bell for a row a rollback then discards
        # (audit M8). Capture the payload now (values, not the ORM object).
        if _wants_in_app(channel):
            sse_event = {
                "event": "notification",
                "id": notif.id,
                "data": {
                    "id": notif.id,
                    "category": notif.category.value,
                    "link_url": notif.link_url,
                    "created_at": notif.created_at.isoformat() if notif.created_at else None,
                    "payload": notif.payload_json,
                },
            }
            _queue_sse_event(db, user.id, sse_event)

    if _wants_email(channel) and email_to:
        try:
            from . import mail_log
            from . import site as site_svc

            slug = template_slug or category.value
            site_url = site_svc.get_site_url(db)
            # Render ONCE: the same (subject, text, html) is both logged (masked)
            # and enqueued (unmasked, for the real send) - never re-rendered, so
            # the stored body matches what was sent. render_email injects the
            # Manage/Unsubscribe footer for this recipient + category.
            # The page this notification is about, for a mail's button: every
            # alert mail used to link to the System page, whatever it was about.
            mail_ctx = payload
            if link_url and "page_url" not in payload:
                page_url = link_url if link_url.startswith(("http://", "https://")) else f"{site_url}{link_url}"
                mail_ctx = {**payload, "page_url": page_url}
            subject, text, html = email_svc.render_email(
                user.locale,
                slug,
                mail_ctx,
                app_url=site_url,
                site_timezone=site_svc.get_site_timezone(db),
                app_name=site_svc.get_app_name(db),
                db=db,
                recipient_user_id=user.id,
                category=category.value,
            )
            list_unsub = email_svc.list_unsubscribe_header(user.id, category.value, site_url)
            eid = mail_log.record_queued(
                db,
                recipient_email=email_to,
                recipient_user_id=user.id,
                category=category.value,
                template_slug=slug,
                subject=subject,
                text_body=text,
                html_body=html,
            )
            # Enqueue the send AFTER the caller commits: the mail-log row (eid)
            # is written in the caller's transaction, so a rollback must take
            # the email with it, and the worker must not pick up the job before
            # the row is durable (audit M8). Deferred via the session's
            # after-commit hook; dropped on rollback.
            queue_email_job(
                db,
                {
                    "to": email_to,
                    "subject": subject,
                    "text_body": text,
                    "html_body": html,
                    "email_log_id": eid,
                    "list_unsubscribe": list_unsub,
                },
            )
        except Exception:
            logger.exception(
                "failed to render/enqueue email for category=%s user_id=%d",
                category.value,
                user.id,
            )

    return notif
