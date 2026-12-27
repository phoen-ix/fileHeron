"""Outbound webhook fan-out (v1.19.0).

`emit` is the single entry point: given an event name + payload it enqueues a
delivery job per subscribed, active webhook. It is **best-effort** - it never
raises into the caller, because a webhook config problem must never break a
share / download / quarantine.

Deliberately it does NOT write a `webhook_deliveries` row: the caller's
transaction hasn't committed yet, so a row written here could be invisible (or
rolled back) when the worker runs. The worker creates + owns the delivery row
from the enqueued args instead - no cross-transaction dependency, no race.
"""

from __future__ import annotations

import hashlib
import hmac
import logging

from sqlalchemy.orm import Session

from ..models.audit_log import AuditEventType
from ..models.webhook import Webhook
from ..utils.crypto import random_token
from ..utils.net import assert_public_http_url
from ..utils.timeutil import utc_now_aware
from . import job_queue

logger = logging.getLogger("fileheron.webhook")

# Synthetic (non-audit) event for operational alerts (cron failure, low disk…).
OPS_ALERT_EVENT = "ops.alert"

# The events an admin may subscribe a webhook to. A curated subset of audit
# events (the business-meaningful ones) plus the synthetic ops alert. Surfaced
# to the UI via GET /api/admin/webhooks/events.
WEBHOOK_EVENTS: list[str] = [
    AuditEventType.share_created.value,
    AuditEventType.share_downloaded.value,
    AuditEventType.file_downloaded.value,
    AuditEventType.share_revoked.value,
    AuditEventType.share_expired.value,
    AuditEventType.file_quarantined.value,
    AuditEventType.public_link_consumed.value,
    # Secrets (v2.24.0): metadata only - never the content, a token or an address.
    AuditEventType.secret_created.value,
    AuditEventType.secret_viewed.value,
    AuditEventType.secret_burned.value,
    AuditEventType.secret_request_created.value,
    AuditEventType.secret_request_answered.value,
    AuditEventType.oidc_linked.value,
    AuditEventType.user_erased.value,
    AuditEventType.anomaly_detected.value,
    OPS_ALERT_EVENT,
]
_WEBHOOK_EVENTS_SET = set(WEBHOOK_EVENTS)


def is_webhook_event(event_type: str) -> bool:
    return event_type in _WEBHOOK_EVENTS_SET


def assert_target_allowed(url: str) -> None:
    """The ONE address policy for a webhook URL - at create, at update and on
    every delivery attempt (a config-backup import writes rows past the first
    two). Raises AppError(400, URL_BLOCKED / URL_NOT_ALLOWED).

    A self-hosted receiver on the LAN is legitimate, so private ranges pass -
    except this instance's own compose network and its gateway (the docker
    host). Admitted, a compromised admin session could point a webhook at
    `http://tusd:8080/` or the bridge gateway, press Test, and read the delivery
    log (status, refused, timeout) as a port scan of the host and the compose
    services, or POST blind to anything there that trusts the network.
    """
    assert_public_http_url(url, allow_private=True, require_https=False, refuse_own_networks=True)


def generate_secret() -> str:
    """A fresh HMAC signing secret (shown once to the admin)."""
    return random_token(32)


def sign(secret: str, body: bytes) -> str:
    """`sha256=<hex>` - the X-Webhook-Signature header value."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _subscribed(wh: Webhook, event_type: str) -> bool:
    types = wh.event_types or []
    return "*" in types or event_type in types


def emit_after_commit(db: Session, event_type: str, payload: dict) -> None:
    """Fan out AFTER the caller's commit, from a session of its own - and only
    once the caller's session has given its connection back
    (`database.run_after_release`): taking a second connection while the request
    still held its first locked the whole app at 100 concurrent downloads.

    `run_after_commit` fires inside SQLAlchemy's `after_commit` event, where the
    originating session is in `committed` state and raises InvalidRequestError
    on any SQL. `emit` opens with `db.query(Webhook)`, so every deferred emit
    raised, was swallowed by emit's never-raise guard, and delivered nothing -
    with no `webhook_deliveries` row to show for it, because the worker owns
    that row (audit #2). A fresh session has its own transaction and is under no
    such restriction; it only reads subscriptions.

    `occurred_at` is stamped HERE, while the event happens, and rides in the
    job's payload, so every attempt signs the same event time. The worker used
    to stamp its own send time per attempt (a retried event arrived up to ~2
    minutes "late", with a different time per attempt) and without an offset,
    which a receiver parsing local time filed hours off.
    """
    from ..database import SessionLocal, run_after_release

    payload = {**payload, "occurred_at": utc_now_aware().isoformat()}

    def _fan_out() -> None:
        s = SessionLocal()
        try:
            emit(s, event_type, payload)
        finally:
            s.close()

    run_after_release(db, _fan_out)


def emit(db: Session, event_type: str, payload: dict) -> int:
    """Enqueue a delivery for every active webhook subscribed to `event_type`.
    Returns how many were enqueued. Never raises."""
    enqueued = 0
    try:
        webhooks = db.query(Webhook).filter(Webhook.active.is_(True)).all()
        # One pool for the whole fan-out. Per-endpoint enqueue meant one event
        # loop and one ARQ connection pool per subscribed webhook, built and
        # torn down serially inside the originating request (audit 2026-07-30,
        # the same shape as dos-15 on the notification path).
        jobs: list[tuple[str, tuple, dict]] = [
            ("webhook_deliver", (wh.id, event_type, payload), {}) for wh in webhooks if _subscribed(wh, event_type)
        ]
        job_queue.enqueue_many(jobs)
        enqueued = len(jobs)
    except Exception:
        # A webhook problem must never break the originating action.
        logger.exception("webhook.emit failed for event=%s", event_type)
    return enqueued
