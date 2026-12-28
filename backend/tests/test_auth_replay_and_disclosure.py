"""Credential replay, state disclosure, and two gates that were simply absent.

authn-3: TOTP anti-replay stamped the CURRENT server step rather than the step
the submitted code belonged to. With a +/-2 window, a code from step N-1 was
accepted, recorded as N, and then still satisfied `last_used_counter < N+1` one
tick later - so a captured code stayed usable for roughly another minute after
its first successful use.

authn-4: the WebAuthn challenge was read with `get`, never deleted. The same
signed assertion could be replayed to /complete for the full 300s TTL.

crypto-10: `verify_token` branched on revoked/expired/disabled BEFORE the
constant-time secret comparison. The 8-hex prefix is not a secret - it is
indexed, logged, and shown in the admin UI - so holding one was enough to learn
whether a token existed and what had happened to it.

authz-6: the SSE stream routes resolve the user themselves instead of going
through `get_actor`, so the mandatory-2FA gate applied to every other
session-authenticated route was absent there.

authn-9: /api/auth/resend-verification minted a token, committed it, stashed it
on `request.state` and returned 200 without sending anything.

All from the 2026-07-30 audit.
"""

from __future__ import annotations

import pyotp
import pytest

from app.middleware.errors import AppError
from app.models.user import UserRole
from app.models.user_totp import UserTOTP
from app.services import api_token as api_token_svc
from app.services import totp as totp_svc
from app.utils.crypto import encrypt_totp_secret
from app.utils.timeutil import utc_now

# --- authn-3: TOTP replay ---------------------------------------------------


@pytest.fixture
def totp_user(db, make_user):
    secret = pyotp.random_base32()
    u = make_user(email="t@test.local", role=UserRole.employee)
    db.add(UserTOTP(user_id=u.id, secret_encrypted=encrypt_totp_secret(secret), enabled_at=utc_now()))
    db.commit()
    db.refresh(u)
    return u, secret


def test_a_used_code_cannot_be_replayed_from_an_earlier_step(db, totp_user, monkeypatch):
    """The defect itself: submit a code from one step back, then replay it after
    the clock advances. Under the old logic the second attempt succeeded."""
    user, secret = totp_user
    t = pyotp.TOTP(secret)
    now = int(utc_now().replace(tzinfo=None).timestamp())

    class _Clock:
        value = now

    class _FrozenDatetime:
        """`datetime` is immutable, so its `now` cannot be monkeypatched.
        Replace the module's reference to the class instead."""

        @staticmethod
        def now(tz=None):
            import datetime as _dt

            return _dt.datetime.fromtimestamp(_Clock.value, tz=tz)

    monkeypatch.setattr(totp_svc, "datetime", _FrozenDatetime)

    old_step = now // 30 - 1
    code = t.at(old_step * 30)

    assert totp_svc.verify_at_login(db, user=user, code=code) is True

    # One step later the same code is still inside the +/-2 tolerance window.
    _Clock.value = now + 30
    assert totp_svc.verify_at_login(db, user=user, code=code) is False, (
        "a code accepted once was replayable on the next step"
    )


def test_the_counter_records_the_matched_step_not_the_current_one(db, totp_user):
    user, secret = totp_user
    t = pyotp.TOTP(secret)
    now = int(utc_now().replace(tzinfo=None).timestamp())
    old_step = now // 30 - 2

    assert totp_svc.verify_at_login(db, user=user, code=t.at(old_step * 30)) is True
    db.refresh(user.totp)
    assert user.totp.last_used_counter == old_step


def test_a_current_code_still_works(db, totp_user):
    """Control: tightening replay must not start rejecting valid logins."""
    user, secret = totp_user
    assert totp_svc.verify_at_login(db, user=user, code=pyotp.TOTP(secret).now()) is True


def test_immediate_replay_of_the_current_code_is_still_refused(db, totp_user):
    """Control on the original guarantee, which must survive the change."""
    user, secret = totp_user
    code = pyotp.TOTP(secret).now()
    assert totp_svc.verify_at_login(db, user=user, code=code) is True
    assert totp_svc.verify_at_login(db, user=user, code=code) is False


# --- authn-4: WebAuthn challenge single-use ---------------------------------


def test_webauthn_challenges_are_consumed_not_merely_read():
    """`get` leaves the challenge in Redis for its full 300s TTL, so the same
    assertion replays. Asserted at the source level, over EVERY challenge-key
    constant the module defines, so a new ceremony is covered the day it lands
    (passkey sign-in added a third). The passkey sign-in path is also pinned
    behaviourally, through `_webauthn_helpers.install_challenge_store`:
    `test_passkey_signin.py::test_a_signin_challenge_is_single_use`."""
    import inspect

    from app.services import webauthn

    src = inspect.getsource(webauthn)
    keys = [
        name
        for name, value in vars(webauthn).items()
        if name.endswith("_KEY") and isinstance(value, str) and value.startswith("fh:webauthn:")
    ]
    assert len(keys) >= 3, keys
    for name in keys:
        assert f'getdel(f"{{{name}}}' in src, f"the {name} challenge is never consumed"
        assert f'r.get(f"{{{name}}}' not in src, f"the {name} challenge is read non-destructively"
    assert src.count("getdel(") == len(keys)


# --- crypto-10: state disclosure before proof of possession -----------------


@pytest.fixture
def revoked_token(db, make_user):
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    rec, plaintext = api_token_svc.create_token(db, owner=owner, name="t", scopes=None)
    db.commit()
    rec.revoked_at = utc_now()
    db.commit()
    return plaintext, rec


def test_a_wrong_secret_on_a_revoked_token_says_only_invalid(db, revoked_token):
    """The prefix is public. Sending it with garbage must not reveal that a
    token exists and was revoked."""
    plaintext, rec = revoked_token
    prefix = plaintext.split("_")[1]
    forged = f"fh_{prefix}_{'A' * 43}"

    with pytest.raises(AppError) as exc:
        api_token_svc.verify_token(db, token_str=forged)
    assert exc.value.code == "INVALID_API_TOKEN"
    assert "revoked" not in exc.value.message.lower(), (
        "revocation state disclosed to someone who never proved possession"
    )


def test_the_real_holder_still_learns_it_was_revoked(db, revoked_token):
    """Control: the differentiated codes are good UX and must survive for
    whoever actually holds the secret."""
    plaintext, _rec = revoked_token
    with pytest.raises(AppError) as exc:
        api_token_svc.verify_token(db, token_str=plaintext)
    assert "revoked" in exc.value.message.lower()


# --- authn-9: the mail that was never sent ----------------------------------


@pytest.mark.asyncio
async def test_resend_verification_mails_a_link_that_verifies(db, make_user, client, monkeypatch):
    """The template, subject, placeholder spec and mail-log masking all existed;
    only the sender was missing, so "resend" returned 200 and did nothing.
    (Two tests here looked for the sender's name in the source; this one asks
    for the mail and follows its link.)"""
    import re

    from app.config import settings as app_settings
    from app.services import email as email_svc
    from app.services.jwt_session import create_access_token

    sent: list[dict] = []

    async def _record(**mail):
        sent.append(mail)

    monkeypatch.setattr(email_svc, "send_resolved", _record)
    user = make_user(email="new@test.local", role=UserRole.client)
    user.email_verified = False
    db.commit()
    token, _exp = create_access_token(user.id, app_settings)
    headers = {"Authorization": f"Bearer {token}"}

    first = await client.post("/api/auth/resend-verification", headers=headers)
    assert first.status_code == 200, first.text
    assert [m["to"] for m in sent] == ["new@test.local"]
    link = re.search(r"/verify-email/([A-Za-z0-9_-]+)", sent[0]["text_body"])
    assert link, sent[0]["text_body"]

    done = await client.post("/api/auth/verify-email", json={"token": link.group(1)})
    assert done.status_code == 200, done.text
    db.refresh(user)
    assert user.email_verified is True

    again = await client.post("/api/auth/resend-verification", headers=headers)
    assert again.json()["already_verified"] is True
    assert len(sent) == 1, "a verified address was mailed again"
