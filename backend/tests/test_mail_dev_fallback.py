"""With no SMTP host, `utils/emailing.send_email` sends nothing - and what it
does instead depends on the environment (audit M13).

In production, nothing of the mail reaches stdout or the logs but its recipient
and subject. A body carries live one-time tokens (a password reset, an invite, a
secret's link) and container logs are readable by anyone with log access; the
admin mail log keeps a masked copy. Outside production the whole mail is printed
on purpose: `e2e/helpers.ts::tokenFromStdout` reads the reset and register tokens
from exactly that printout, so it has to stay.
"""

from __future__ import annotations

import logging

import pytest

from app.config import settings
from app.models.audit_log import AuditEventType, AuditLog
from app.models.email_log import EmailLog, EmailStatus, EmailVia
from app.services import email as email_svc
from app.services import mail_log

# conftest replaces `email_svc.send_resolved` with a no-op for every test; this
# is the real one, taken before that.
from app.services.email import send_resolved as real_send_resolved
from app.utils.emailing import NOT_CONFIGURED_ERROR_CLASS, Delivery, SmtpConfig, send_email
from app.workers import send_email as worker_mod

TOKEN = "Tk3nCanary9f8e7d6c5b4a"
TO = "anna@example.test"
SUBJECT = "Reset your password"


_NO_SMTP = SmtpConfig(
    host="",
    port=587,
    user="",
    password="",
    from_email="noreply@example.test",
    from_name="file:Heron",
)


async def _send_without_smtp() -> Delivery:
    cfg = _NO_SMTP
    assert not cfg.is_configured
    return await send_email(
        cfg=cfg,
        to=TO,
        subject=SUBJECT,
        text_body=f"Reset it here: https://files.example.test/reset-password/{TOKEN}\n",
        html_body=f'<a href="https://files.example.test/reset-password/{TOKEN}">Reset</a>',
    )


async def test_production_prints_and_logs_no_part_of_the_body(monkeypatch, capsys, caplog):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert settings.is_production, "the production branch must be the one under test"
    with caplog.at_level(logging.DEBUG):
        await _send_without_smtp()

    out = capsys.readouterr()
    assert TOKEN not in out.out and TOKEN not in out.err
    assert "reset-password" not in out.out
    for record in caplog.records:
        assert TOKEN not in record.getMessage()
        assert TOKEN not in repr(record.__dict__)
    (record,) = [r for r in caplog.records if r.name == "fileheron.email"]
    assert record.levelno == logging.ERROR
    assert "EMAIL NOT SENT" in record.getMessage()
    assert (record.to, record.subject) == (TO, SUBJECT)


async def test_outside_production_the_whole_mail_is_printed(monkeypatch, capsys):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert not settings.is_production
    await _send_without_smtp()

    out = capsys.readouterr().out
    # The shape tokenFromStdout matches: /<kind>/<token>.
    assert f"/reset-password/{TOKEN}" in out
    assert f"EMAIL DEV → {TO}" in out


# --- what the mail log says about a mail that could not leave -----------------
#
# `send_email` returned None on all three paths and both callers logged every
# mail as "sent". On a fresh production install with no mail server the first
# invitation was listed as sent, the admin's Overview showed nothing to attend
# to, and nothing had left (promotion analysis, F-025).


async def test_send_email_says_what_it_did(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert await _send_without_smtp() is Delivery.not_configured
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert await _send_without_smtp() is Delivery.printed


def _queued(db) -> int:
    eid = mail_log.record_queued(
        db,
        recipient_email=TO,
        recipient_user_id=None,
        category="share_created",
        template_slug="share_created",
        subject=SUBJECT,
        text_body="hi",
        html_body=None,
    )
    db.commit()
    return eid


@pytest.mark.asyncio
async def test_a_queued_mail_with_no_mail_server_is_logged_as_not_sent(db, monkeypatch):
    """The worker, with the real `send_email`, in production."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(worker_mod, "resolve_smtp_config", lambda _db: _NO_SMTP)
    eid = _queued(db)

    out = await worker_mod.send_email_job({"job_try": 1}, to=TO, subject=SUBJECT, text_body="hi", email_log_id=eid)

    assert out == {"email_log_id": eid, "status": "failed"}
    db.expire_all()
    row = db.get(EmailLog, eid)
    assert row.status == EmailStatus.failed
    assert row.error_class == NOT_CONFIGURED_ERROR_CLASS
    assert "No mail server is configured" in row.error_message and "Outgoing mail (SMTP)" in row.error_message
    assert row.via != EmailVia.dev_fallback, "a mail that can be resent once mail works must stay resendable"
    # Nothing is wrong with the address: no undeliverable alarm per mail.
    assert db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.email_undeliverable.value).count() == 0


@pytest.mark.asyncio
async def test_outside_production_a_queued_mail_is_still_the_printed_fallback(db, monkeypatch, capsys):
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(worker_mod, "resolve_smtp_config", lambda _db: _NO_SMTP)
    eid = _queued(db)

    out = await worker_mod.send_email_job({"job_try": 1}, to=TO, subject=SUBJECT, text_body="hi", email_log_id=eid)

    assert out["status"] == "sent"
    db.expire_all()
    row = db.get(EmailLog, eid)
    assert (row.status, row.via) == (EmailStatus.sent, EmailVia.dev_fallback)
    assert f"EMAIL DEV → {TO}" in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "status", "via", "error_class"),
    [
        ("production", EmailStatus.failed, EmailVia.direct, NOT_CONFIGURED_ERROR_CLASS),
        ("development", EmailStatus.sent, EmailVia.dev_fallback, None),
    ],
)
async def test_a_direct_mail_with_no_mail_server_is_logged_for_what_it_is(
    db, monkeypatch, capsys, environment, status, via, error_class
):
    """The direct sender (invitation, reset, verification). It does not raise:
    the flow that called it goes on, as it always did."""
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(email_svc, "resolve_smtp_config", lambda _db: _NO_SMTP)

    await real_send_resolved(to=TO, subject=SUBJECT, text_body="the invitation", html_body=None, category="invite")

    capsys.readouterr()
    db.expire_all()
    (row,) = db.query(EmailLog).all()
    assert (row.status, row.via, row.error_class) == (status, via, error_class)
    assert row.recipient_email == TO
