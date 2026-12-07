"""The attempt that locks an account answers before the lockout warning is mailed.

The warning used to be sent inside the request: the attempt that crossed
LOCKOUT_THRESHOLD waited for the whole SMTP round trip (connect, TLS, DATA - up
to the 20 s timeout) before its 401, while an unknown address answered after one
Argon2 verify. That one response's latency told an outsider whether the account
exists - the oracle forgot-password had already been moved off the request path
to close. The dedup mark is now committed first and the mail goes from a
detached task.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import pyotp
import pytest

from app.models.user import User
from app.services import auth as auth_svc
from app.services import email as email_svc

PW = "LongCorrectHorse123!"


@pytest.fixture
def slow_smtp(monkeypatch):
    """A lockout warning send that does not finish until the test releases it."""
    release = asyncio.Event()
    sent: list[str] = []

    async def _send(**kwargs):
        await release.wait()
        sent.append(kwargs["to"])

    monkeypatch.setattr(email_svc, "send_lockout_warning_email", _send)
    return release, sent


def _with_totp(db, user: User) -> None:
    from app.models.user_totp import UserTOTP
    from app.utils.crypto import encrypt_totp_secret

    db.add(
        UserTOTP(
            user_id=user.id,
            secret_encrypted=encrypt_totp_secret(pyotp.random_base32()),
            enabled_at=datetime.now(tz=timezone.utc).replace(tzinfo=None),
            last_used_counter=0,
        )
    )
    db.commit()


# The three places a failure can lock the account: a wrong password, a wrong
# TOTP code after the right password, a wrong recovery code after it.
_ATTEMPTS = {
    "password": ("/api/auth/login", {"password": "WrongHorse123!!"}),
    "totp": ("/api/auth/login", {"password": PW, "totp_code": "000000"}),
    "recovery": ("/api/auth/login/recovery", {"password": PW, "recovery_code": "0000-0000"}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("factor", sorted(_ATTEMPTS))
async def test_the_locking_attempt_answers_while_the_mail_is_still_in_flight(factor, make_user, client, db, slow_smtp):
    release, sent = slow_smtp
    user = make_user(email="alice@test.local", password=PW)
    if factor != "password":
        _with_totp(db, user)
    url, body = _ATTEMPTS[factor]
    body = {"email": "alice@test.local", **body}

    for _ in range(4):
        assert (await client.post(url, json=body)).status_code == 401

    # The fifth failure locks the account. Awaiting the send here would hang on
    # the stub until the timeout - which is exactly the latency the finding is.
    fifth = await asyncio.wait_for(client.post(url, json=body), timeout=5)
    assert fifth.status_code == 401
    assert sent == [], "the response waited for the mail"

    db.expire_all()
    locked = db.get(User, user.id)
    assert locked.locked_until is not None
    assert locked.lockout_email_sent_at is not None, "the dedup mark must be committed before the send"

    release.set()
    await asyncio.gather(*auth_svc._lockout_mail_tasks)
    assert sent == ["alice@test.local"], "the warning must still go out, to the stored address"


@pytest.mark.asyncio
async def test_a_failed_send_is_logged_by_the_task(make_user, client, db, monkeypatch, caplog):
    """The caller has its 401 by the time the send fails, so the task itself
    must record the failure - an exception escaping a detached task surfaces
    nowhere."""
    user = make_user(email="bob@test.local", password=PW)
    attempts: list[str] = []

    async def _refused(**kwargs):
        attempts.append(kwargs["to"])
        raise ConnectionRefusedError("smtp down")

    monkeypatch.setattr(email_svc, "send_lockout_warning_email", _refused)
    with caplog.at_level(logging.WARNING, logger="fileheron.auth"):
        for _ in range(5):
            r = await client.post("/api/auth/login", json={"email": "bob@test.local", "password": "nope-nope-nope"})
            assert r.status_code == 401
        await asyncio.gather(*auth_svc._lockout_mail_tasks)

    assert attempts == ["bob@test.local"]
    assert [r.exc_info[0] for r in caplog.records if r.name == "fileheron.auth" and r.exc_info] == [
        ConnectionRefusedError
    ]
    db.expire_all()
    assert db.get(User, user.id).lockout_email_sent_at is not None
