"""A one-time link never lands in a mail subject, and a logged subject is masked.

The template editor refused only UNKNOWN placeholders, so `[RESET_LINK]`,
`[SECRET_LINK]` or `[DOWNLOAD_LINK]` were accepted in an override SUBJECT. The
mail log masks bodies only, so every live reset token or secret link was then
stored in `email_log.subject` - listed, searchable, in the CSV export - and in
the `email_undeliverable` audit row and the production no-SMTP log line
(audit 2026-12-06, B4-06).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import settings
from app.models.email_log import EmailLog, EmailStatus, EmailVia
from app.models.email_template_override import EmailTemplateOverride
from app.models.user import UserRole
from app.services import email as email_svc
from app.services import email_placeholders as ep
from app.services import mail_log

PW = "Pass12345678!"
_BASE = "/api/admin/settings/email-templates"
LIVE = "LiveTok3n_abcdef0123456789"


async def _admin(make_user, login_as):
    make_user(email="tpl@test.local", role=UserRole.admin, password=PW)
    token, _ = await login_as("tpl@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


def _auth_link_cases():
    """Every (slug, token) the registry marks as a one-time link."""
    return sorted((slug, p.token) for slug, spec in ep.REGISTRY.items() for p in spec.placeholders if p.auth_link)


def test_the_registry_has_auth_links_to_check():
    assert len(_auth_link_cases()) >= 8


@pytest.mark.asyncio
@pytest.mark.parametrize(("slug", "token"), _auth_link_cases())
async def test_an_auth_link_is_refused_in_an_override_subject(make_user, db, client, login_as, slug, token):
    headers = await _admin(make_user, login_as)
    body = "".join(f"<p>{t}</p>" for t in sorted(ep.required_tokens(slug))) or "<p>x</p>"

    resp = await client.put(f"{_BASE}/{slug}/en", json={"subject": f"Open {token}", "body_html": body}, headers=headers)

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "LINK_PLACEHOLDER_IN_SUBJECT"
    assert resp.json()["details"] == {"placeholders": [token]}
    assert db.query(EmailTemplateOverride).filter_by(slug=slug).count() == 0


@pytest.mark.asyncio
async def test_preview_refuses_it_too(make_user, client, login_as):
    headers = await _admin(make_user, login_as)

    resp = await client.post(
        f"{_BASE}/reset_password/en/preview",
        json={"subject": "Reset: [RESET_LINK]", "body_html": "<p>[RESET_LINK]</p>"},
        headers=headers,
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "LINK_PLACEHOLDER_IN_SUBJECT"


@pytest.mark.asyncio
async def test_an_ordinary_link_may_go_in_the_subject(make_user, client, login_as):
    """Control: `[SHARE_LINK]` needs a sign-in to open, and `lockout_warning`'s
    `[RESET_LINK]` is the forgot-password page - neither is a credential."""
    headers = await _admin(make_user, login_as)

    share = await client.put(
        f"{_BASE}/share_created/en", json={"subject": "See [SHARE_LINK]", "body_html": "<p>x</p>"}, headers=headers
    )
    lockout = await client.put(
        f"{_BASE}/lockout_warning/en", json={"subject": "Help: [RESET_LINK]", "body_html": "<p>x</p>"}, headers=headers
    )

    assert share.status_code == 200, share.text
    assert lockout.status_code == 200, lockout.text


def test_a_stored_override_from_before_the_check_does_not_put_the_link_in_the_subject():
    """Rows saved before the editor refused it still render: the subject keeps
    the placeholder instead of the live link, which still reaches the body."""
    reset_url = f"https://files.example/reset-password/{LIVE}"
    ov = SimpleNamespace(subject="Reset: [RESET_LINK]", body_html="<p>[RESET_LINK]</p>")

    subject, text, _html = email_svc.render_override(ov, "reset_password", "en", {"reset_url": reset_url})

    assert LIVE not in subject
    assert subject == "Reset: [RESET_LINK]"
    assert reset_url in text


@pytest.mark.parametrize(
    "link",
    [
        f"https://files.example/reset-password/{LIVE}",
        f"https://files.example{settings.SECRET_LINK_BASE_PATH}#{LIVE}",
        f"https://files.example{settings.PUBLIC_LINK_BASE_PATH}/{LIVE}",
    ],
    ids=["reset", "secret", "public-link"],
)
def test_the_mail_log_masks_a_token_in_the_subject(db, link):
    queued = mail_log.record_queued(
        db,
        recipient_email="r@example.com",
        recipient_user_id=None,
        category="share_created",
        template_slug="share_created",
        subject=f"Open {link}",
        text_body="body",
        html_body=None,
    )
    direct = mail_log.record_direct(
        db,
        recipient_email="r@example.com",
        recipient_user_id=None,
        category="share_created",
        template_slug="share_created",
        via=EmailVia.direct,
        subject=f"Open {link}",
        text_body="body",
        html_body=None,
        status=EmailStatus.sent,
    )
    db.commit()

    for row_id in (queued, direct):
        row = db.get(EmailLog, row_id)
        assert LIVE not in row.subject
        assert "<redacted>" in row.subject
        # A row whose stored content was redacted cannot be resent faithfully.
        assert row.masked is True


def test_an_ordinary_subject_is_logged_as_is(db):
    row_id = mail_log.record_direct(
        db,
        recipient_email="r@example.com",
        recipient_user_id=None,
        category="share_created",
        template_slug="share_created",
        via=EmailVia.direct,
        subject="Ada shared Q2 designs",
        text_body="body",
        html_body=None,
        status=EmailStatus.sent,
    )
    db.commit()

    row = db.get(EmailLog, row_id)
    assert row.subject == "Ada shared Q2 designs"
    assert row.masked is False
