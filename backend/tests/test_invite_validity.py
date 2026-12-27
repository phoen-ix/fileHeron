"""How long an invitation is valid, and what the inviter is told before sending.

An invitation was valid for a fixed 24 hours - three default arguments in
`services/invite.py`, the mail's text and the form's help line each said so -
and one sent on a Friday afternoon was dead by Monday (promotion analysis,
F-010). It is the admin's setting now (`security.invite_ttl_hours`, 7 days), the
mail states the date, and `/api/account/invite-info` tells the form the
validity and whether a mail leaves at all (F-025).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.config import settings
from app.models.invite_token import InviteToken
from app.models.user import UserRole
from app.services import email as email_svc
from app.services import invite as invite_svc
from app.services import settings as settings_svc
from app.utils.emailing import SmtpConfig
from app.utils.timeutil import utc_now

PW = "LongCorrectHorse123!"


async def _headers(login_as, make_user, role: UserRole) -> dict[str, str]:
    make_user(email=f"{role.value}@test.local", password=PW, role=role)
    token, _ = await login_as(f"{role.value}@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


def _hours_left(invite: InviteToken) -> float:
    return (invite.expires_at - utc_now()).total_seconds() / 3600


async def _invite(client, headers, email: str) -> InviteToken:
    r = await client.post(
        "/api/account/invite",
        json={"email": email, "display_name_hint": "Ada", "target_role": "client"},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r


@pytest.mark.asyncio
async def test_an_invitation_is_valid_for_seven_days_unless_the_admin_says_otherwise(client, login_as, make_user, db):
    headers = await _headers(login_as, make_user, UserRole.admin)
    await _invite(client, headers, "first@example.org")
    first = db.query(InviteToken).filter(InviteToken.email == "first@example.org").one()
    assert 167.9 < _hours_left(first) <= 168

    settings_svc.set_value(db, key=settings_svc.Keys.INVITE_TTL_HOURS, value="48", actor=None)
    db.commit()
    await _invite(client, headers, "second@example.org")
    second = db.query(InviteToken).filter(InviteToken.email == "second@example.org").one()
    assert 47.9 < _hours_left(second) <= 48


@pytest.mark.asyncio
async def test_a_renewed_link_gets_the_setting_too(make_user, db):
    admin = make_user(email="admin2@test.local", role=UserRole.admin)
    invite, _ = invite_svc.create_invite(db, email="renew@example.org", target_role=UserRole.client, created_by=admin)
    invite.expires_at = utc_now() - timedelta(hours=1)
    db.flush()
    invite_svc.regenerate_invite(db, invite=invite, actor=admin)
    assert 167.9 < _hours_left(invite) <= 168
    # An explicit lifetime still wins (callers that pass one mean it).
    invite_svc.regenerate_invite(db, invite=invite, actor=admin, ttl=timedelta(hours=2))
    assert 1.9 < _hours_left(invite) <= 2


_SMTP = SmtpConfig(host="smtp.example.org", port=587, user="u", password="p", from_email="f@example.org", from_name="F")
_NO_SMTP = SmtpConfig(host="", port=587, user="", password="", from_email="f@example.org", from_name="F")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "cfg", "sends"),
    [
        ("production", _NO_SMTP, False),
        ("production", _SMTP, True),
        # Outside production an unsent mail is printed to the log: the dev flow.
        ("development", _NO_SMTP, True),
    ],
)
async def test_the_form_is_told_whether_an_invitation_mail_leaves(
    client, login_as, make_user, db, monkeypatch, environment, cfg, sends
):
    headers = await _headers(login_as, make_user, UserRole.employee)
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(email_svc, "resolve_smtp_config", lambda _db: cfg)
    r = await client.get("/api/account/invite-info", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"valid_hours": 168, "sends_mail": sends}


@pytest.mark.asyncio
async def test_the_info_follows_the_setting_and_is_for_those_who_may_invite(client, login_as, make_user, db):
    settings_svc.set_value(db, key=settings_svc.Keys.INVITE_TTL_HOURS, value="36", actor=None)
    db.commit()
    admin = await _headers(login_as, make_user, UserRole.admin)
    assert (await client.get("/api/account/invite-info", headers=admin)).json()["valid_hours"] == 36
    outsider = await _headers(login_as, make_user, UserRole.client)
    assert (await client.get("/api/account/invite-info", headers=outsider)).status_code == 403
    assert (await client.get("/api/account/invite-info")).status_code == 401


@pytest.mark.parametrize(("locale", "words"), [("en", "This invite is valid until"), ("de", "Die Einladung ist bis")])
def test_the_mail_states_the_date_the_link_ends(db, locale, words):
    """It said "24 hours" in its text, whatever the link's real lifetime."""
    expires = datetime(2027, 1, 9, 14, 30)
    ctx = {
        "display_name_hint": "Ada",
        "inviter_display_name": "Anna Berger",
        "register_url": "https://files.example.org/register/SAMPLETOKEN",
        "expires_at": expires,
    }
    _subject, text, html = email_svc.render_email(
        locale,
        "invite",
        ctx,
        app_url="https://files.example.org",
        site_timezone="UTC",
        db=db,
        recipient_email="ada@example.org",
        category="invite",
    )
    for body in (text, html):
        assert words in body
        assert "2027" in body and "14:30" in body, body
        assert "24 hours" not in body and "24 Stunden" not in body
