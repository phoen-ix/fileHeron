"""Outbound webhooks - emit fan-out, signing, delivery worker, audit hook."""

from __future__ import annotations

import hashlib
import hmac
from contextlib import asynccontextmanager

import pytest

from app.models.webhook import Webhook, WebhookDelivery, WebhookDeliveryStatus
from app.services import webhook as webhook_svc
from app.utils.crypto import encrypt_setting


def _public_dns(monkeypatch):
    """Resolve every host to a public address, so the SSRF re-check passes whatever
    the host's resolver does with example.test (a dev box may map it to loopback)."""
    import socket

    monkeypatch.setattr(
        "app.utils.net.socket.getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port or 443))],
    )


def _mk_webhook(db, *, events, active=True, url="https://example.test/hook", secret="s3cret"):
    wh = Webhook(
        name="wh",
        url=url,
        secret_encrypted=encrypt_setting(secret),
        event_types=events,
        active=active,
    )
    db.add(wh)
    db.commit()
    return wh


# ---- signing ---------------------------------------------------------------


def test_sign_matches_independent_hmac():
    sig = webhook_svc.sign("topsecret", b'{"a":1}')
    expected = hmac.new(b"topsecret", b'{"a":1}', hashlib.sha256).hexdigest()
    assert sig == f"sha256={expected}"


# ---- emit ------------------------------------------------------------------


def test_emit_enqueues_for_subscribed_active_only(db, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.job_queue.enqueue", lambda *a, **kw: calls.append(a))

    sub = _mk_webhook(db, events=["share_created", "file_quarantined"])
    _mk_webhook(db, events=["share_downloaded"])  # not subscribed to share_created
    _mk_webhook(db, events=["share_created"], active=False)  # inactive
    wildcard = _mk_webhook(db, events=["*"])  # subscribes to everything

    n = webhook_svc.emit(db, "share_created", {"target_id": "abc"})
    assert n == 2  # the subscribed one + the wildcard
    enqueued_ids = {a[1] for a in calls}
    assert enqueued_ids == {sub.id, wildcard.id}


def test_emit_never_raises(db, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("redis down")

    monkeypatch.setattr("app.services.job_queue.enqueue", boom)
    _mk_webhook(db, events=["*"])
    # Must swallow the enqueue error - an action must never break on a webhook.
    assert webhook_svc.emit(db, "share_created", {}) == 0


def test_is_webhook_event():
    assert webhook_svc.is_webhook_event("share_created")
    assert webhook_svc.is_webhook_event("ops.alert")
    assert not webhook_svc.is_webhook_event("login_success")


# ---- audit hook ------------------------------------------------------------


def test_record_audit_event_emits_for_allowlisted_only(db, monkeypatch):
    # Collect at the QUEUE boundary, not by replacing `emit`. Replacing it with
    # a list-appending lambda emits no SQL, and so could not reach the defect
    # that made every deferred emit fail against a committed session - see
    # test_deferred_webhook_emit.py (audit #2).
    jobs: list = []
    monkeypatch.setattr(webhook_svc.job_queue, "enqueue_many", lambda batch: jobs.extend(batch))
    _mk_webhook(db, events=["*"])

    from app.models.audit_log import AuditEventType
    from app.services.audit import record_audit_event

    record_audit_event(db, event_type=AuditEventType.share_created, target_type="share", target_id="s1")
    db.commit()
    assert len(jobs) == 1
    assert jobs[0][1][1] == "share_created"

    jobs.clear()
    record_audit_event(db, event_type=AuditEventType.login_success, target_type="user", target_id="1")
    db.commit()
    assert jobs == []


# ---- delivery worker -------------------------------------------------------


class _FakeResp:
    def __init__(self, code):
        self.status_code = code


class _FakeClient:
    def __init__(self, code=None, raise_exc=None):
        self._code = code
        self._raise = raise_exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    @asynccontextmanager
    async def stream(self, method, url, content=None, headers=None):
        assert method == "POST"
        if self._raise:
            raise self._raise
        yield _FakeResp(self._code)


@pytest.mark.asyncio
async def test_webhook_deliver_success(db, monkeypatch):
    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["share_created"], secret="abc123")
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _FakeClient(code=200))
    _public_dns(monkeypatch)

    res = await wd.webhook_deliver(None, wh.id, "share_created", {"target_id": "x"})
    assert res["status"] == "sent"

    row = db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == wh.id).one()
    assert row.status == WebhookDeliveryStatus.sent
    assert row.response_code == 200
    assert row.attempts == 1
    assert row.delivered_at is not None


@pytest.mark.asyncio
async def test_webhook_deliver_retry_then_fail(db, monkeypatch):
    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["share_created"])
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _FakeClient(code=500))
    _public_dns(monkeypatch)

    # First attempt → server error → schedules a retry (status pending).
    res = await wd.webhook_deliver(None, wh.id, "share_created", {})
    assert res["status"] == "retry"
    row = db.query(WebhookDelivery).filter(WebhookDelivery.id == res["delivery_id"]).one()
    assert row.status == WebhookDeliveryStatus.pending

    # Final attempt updates the SAME row → failed (no new row).
    res2 = await wd.webhook_deliver(None, wh.id, "share_created", {}, delivery_id=row.id, attempt=5)
    assert res2["status"] == "failed"
    db.expire_all()
    assert db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == wh.id).count() == 1
    row2 = db.query(WebhookDelivery).filter(WebhookDelivery.id == row.id).one()
    assert row2.status == WebhookDeliveryStatus.failed
    assert row2.error == "HTTP 500"


@pytest.mark.asyncio
async def test_webhook_deliver_skips_inactive(db, monkeypatch):
    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["share_created"], active=False)
    res = await wd.webhook_deliver(None, wh.id, "share_created", {})
    assert res["skipped"] is True


@pytest.mark.asyncio
async def test_a_retry_after_the_webhook_was_switched_off_closes_its_row(db, monkeypatch):
    """The first attempt left a `pending` row and a queued retry; the admin
    then switched the webhook off. The retry skipped and left the row pending
    forever (audit 2026-11-08)."""
    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["share_created"])
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _FakeClient(code=500))
    _public_dns(monkeypatch)
    res = await wd.webhook_deliver(None, wh.id, "share_created", {})
    assert res["status"] == "retry"

    wh.active = False
    db.commit()
    res2 = await wd.webhook_deliver(None, wh.id, "share_created", {}, delivery_id=res["delivery_id"], attempt=2)

    assert res2["skipped"] is True
    db.expire_all()
    row = db.query(WebhookDelivery).filter(WebhookDelivery.id == res["delivery_id"]).one()
    assert row.status == WebhookDeliveryStatus.failed
    assert "deactivated" in row.error


@pytest.mark.asyncio
async def test_an_unresolvable_host_is_retried_not_blocked(db, monkeypatch):
    """Keyed on the guard's structured `details.reason`, not on its message
    text: a DNS blip must not terminally fail a legitimate webhook."""
    import socket

    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["share_created"])

    def _no_dns(*_a, **_k):
        raise socket.gaierror("temporary failure")

    monkeypatch.setattr("app.utils.net.socket.getaddrinfo", _no_dns)
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _FakeClient(raise_exc=OSError("dns")))
    res = await wd.webhook_deliver(None, wh.id, "share_created", {})

    assert res["status"] == "retry", res


# ---- the event time --------------------------------------------------------


class _RecordingClient(_FakeClient):
    bodies: list[bytes] = []

    @asynccontextmanager
    async def stream(self, method, url, content=None, headers=None):
        _RecordingClient.bodies.append(content)
        yield _FakeResp(self._code)


async def _two_attempts(wd, wh_id, payload):
    """A failed first attempt, then its retry - the bodies each one signed."""
    import json

    _RecordingClient.bodies = []
    first = await wd.webhook_deliver(None, wh_id, "share_created", payload)
    assert first["status"] == "retry"
    await wd.webhook_deliver(None, wh_id, "share_created", payload, delivery_id=first["delivery_id"], attempt=2)
    return [json.loads(b) for b in _RecordingClient.bodies]


@pytest.mark.asyncio
async def test_occurred_at_is_the_event_time_with_an_offset_on_every_attempt(db, monkeypatch):
    """The worker stamped `occurred_at` with ITS OWN clock on every attempt and
    no offset: a retried event arrived with a later time per attempt (5/15/30/60
    s backoff), and a receiver reading offset-less ISO as local time filed it
    hours off. The time now comes from the moment the audit row was written."""
    from datetime import datetime, timedelta

    from app.models.audit_log import AuditEventType, AuditLog
    from app.services.audit import record_audit_event
    from app.workers import webhook_deliver as wd

    jobs: list = []
    monkeypatch.setattr(webhook_svc.job_queue, "enqueue_many", lambda batch: jobs.extend(batch))
    wh = _mk_webhook(db, events=["share_created"])
    record_audit_event(db, event_type=AuditEventType.share_created, target_type="share", target_id="s1")
    db.commit()
    ((_name, (_wh_id, _event, payload), _kw),) = jobs
    audit_row = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.share_created.value).one()

    _public_dns(monkeypatch)
    codes = iter([500, 200])
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _RecordingClient(code=next(codes)))
    bodies = await _two_attempts(wd, wh.id, payload)

    stamps = {b["occurred_at"] for b in bodies}
    assert len(stamps) == 1, f"each attempt signed a different event time: {stamps}"
    assert stamps == {payload.get("occurred_at")}, "the event time must ride in the job, stamped at emit"
    occurred = datetime.fromisoformat(stamps.pop())
    assert occurred.utcoffset() == timedelta(0), "occurred_at must carry an explicit UTC offset"
    assert abs(occurred.replace(tzinfo=None) - audit_row.created_at) < timedelta(seconds=2)


@pytest.mark.asyncio
async def test_a_payload_without_an_event_time_keeps_the_deliverys_own(db, monkeypatch):
    """The Test ping (and a job queued before the field existed) carries no
    event time; it takes the delivery row's creation, still one time for every
    attempt and still with an offset."""
    from datetime import datetime, timedelta

    from app.workers import webhook_deliver as wd

    wh = _mk_webhook(db, events=["*"])
    _public_dns(monkeypatch)
    codes = iter([500, 200])
    monkeypatch.setattr(wd.httpx, "AsyncClient", lambda *a, **kw: _RecordingClient(code=next(codes)))
    bodies = await _two_attempts(wd, wh.id, {"metadata": {"ping": True}})

    stamps = {b["occurred_at"] for b in bodies}
    assert len(stamps) == 1, stamps
    row = db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == wh.id).one()
    occurred = datetime.fromisoformat(stamps.pop())
    assert occurred.utcoffset() == timedelta(0)
    assert occurred.replace(tzinfo=None) == row.created_at
