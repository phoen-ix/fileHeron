"""A mail-log resend about an account goes to the account's STORED address.

The resend re-mints the manage-notifications footer token (a second bearer
credential: it reads and changes the user's preferences) and mailed it to the
address logged at send time. After an email change - which ends every session,
and with them every older footer token - a resend handed the OLD mailbox a
fresh, unrevoked 30-day token (audit 2026-12-06, B4-07). CLAUDE.md: mail about
an account goes to the stored address.
"""

from __future__ import annotations

import pytest

from app.models.email_log import EmailLog, EmailStatus, EmailVia
from app.models.user import UserRole
from app.services import job_queue

PW = "Pass12345678!"
_FOOTER = "Manage subscriptions: https://files.example/manage-notifications/<redacted>\n"


@pytest.fixture
def sent(monkeypatch):
    jobs: list[dict] = []

    async def _aenqueue(name, *_args, **kwargs):
        jobs.append({"name": name, **kwargs})

    monkeypatch.setattr(job_queue, "aenqueue", _aenqueue)
    return jobs


def _logged(db, *, to: str, user_id: int | None) -> int:
    row = EmailLog(
        recipient_email=to,
        recipient_user_id=user_id,
        category="share_created",
        template_slug="share_created",
        via=EmailVia.queued,
        status=EmailStatus.sent,
        subject="Ada shared files with you",
        body_text="Files are waiting.\n\n-- \n" + _FOOTER,
        body_html=None,
        masked=False,
        attempts=1,
    )
    db.add(row)
    db.commit()
    return row.id


async def _resend(client, login_as, make_user, row_id):
    make_user(email="mailadmin@test.local", role=UserRole.admin, password=PW)
    token, _ = await login_as("mailadmin@test.local", PW)
    return await client.post(f"/api/admin/mail-log/{row_id}/resend", headers={"Authorization": f"Bearer {token}"})


@pytest.mark.asyncio
async def test_a_resend_after_an_address_change_goes_to_the_new_address(db, make_user, client, login_as, sent):
    user = make_user(email="now@client.example")
    row_id = _logged(db, to="before@client.example", user_id=user.id)

    resp = await _resend(client, login_as, make_user, row_id)

    assert resp.status_code == 200, resp.text
    assert [job["to"] for job in sent] == ["now@client.example"]
    # The footer is live again - for the address the account has now.
    assert "/manage-notifications/<redacted>" not in sent[0]["text_body"]
    db.expire_all()
    assert db.get(EmailLog, resp.json()["new_log_id"]).recipient_email == "now@client.example"


@pytest.mark.asyncio
async def test_a_resend_to_an_unchanged_address_is_unchanged(db, make_user, client, login_as, sent):
    user = make_user(email="same@client.example")
    row_id = _logged(db, to="same@client.example", user_id=user.id)

    resp = await _resend(client, login_as, make_user, row_id)

    assert resp.status_code == 200, resp.text
    assert [job["to"] for job in sent] == ["same@client.example"]


@pytest.mark.asyncio
async def test_a_resend_with_no_account_goes_to_the_logged_address_without_a_token(
    db, make_user, client, login_as, sent
):
    """Recipients without an account (or one deleted since) keep the logged
    address, and the footer link is dropped rather than minted for nobody."""
    row_id = _logged(db, to="outside@partner.example", user_id=None)

    resp = await _resend(client, login_as, make_user, row_id)

    assert resp.status_code == 200, resp.text
    assert [job["to"] for job in sent] == ["outside@partner.example"]
    assert "https://files.example/manage-notifications/\n" in sent[0]["text_body"]
