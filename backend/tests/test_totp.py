"""TOTP / 2FA flow: setup, enable, login challenge, recovery codes, disable."""

from __future__ import annotations

import pyotp
import pytest


async def _login(client, email: str, password: str, totp_code: str | None = None):
    body = {"email": email, "password": password}
    if totp_code is not None:
        body["totp_code"] = totp_code
    return await client.post("/api/auth/login", json=body)


async def _enable_totp(client, email: str, password: str) -> tuple[str, list[str]]:
    """Helper: log in, run the full 2FA setup flow, return (secret_b32, recovery_codes)."""
    login = await _login(client, email, password)
    assert login.status_code == 200, login.text
    access = login.json()["access_token"]

    setup = await client.post("/api/account/2fa/setup", headers={"Authorization": f"Bearer {access}"})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret_b32"]

    code = pyotp.TOTP(secret).now()
    enable = await client.post(
        "/api/account/2fa/enable",
        headers={"Authorization": f"Bearer {access}"},
        json={"code": code, "password": password},
    )
    assert enable.status_code == 200, enable.text
    return secret, enable.json()["recovery_codes"]


@pytest.mark.asyncio
async def test_setup_returns_secret_uri_and_qr(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    login = await _login(client, "alice@test.local", "LongCorrectHorse123!")
    access = login.json()["access_token"]

    setup = await client.post("/api/account/2fa/setup", headers={"Authorization": f"Bearer {access}"})
    assert setup.status_code == 200
    body = setup.json()
    assert len(body["secret_b32"]) >= 16
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    assert body["qr_svg"].startswith("<?xml version=") or body["qr_svg"].startswith("<svg")


@pytest.mark.asyncio
async def test_enable_with_invalid_code_fails(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    login = await _login(client, "alice@test.local", "LongCorrectHorse123!")
    access = login.json()["access_token"]

    await client.post("/api/account/2fa/setup", headers={"Authorization": f"Bearer {access}"})
    bad = await client.post(
        "/api/account/2fa/enable",
        headers={"Authorization": f"Bearer {access}"},
        json={"code": "000000", "password": "LongCorrectHorse123!"},
    )
    assert bad.status_code == 401
    assert bad.json()["code"] == "INVALID_TOTP"


@pytest.mark.asyncio
async def test_enable_returns_ten_recovery_codes(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    secret, codes = await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")
    assert len(codes) == 10
    assert all("-" in c and len(c) == 9 for c in codes)
    assert len(set(codes)) == 10  # all unique


@pytest.mark.asyncio
async def test_login_requires_totp_after_enable(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")

    # Plain login without totp_code is now blocked.
    resp = await _login(client, "alice@test.local", "LongCorrectHorse123!")
    assert resp.status_code == 401
    assert resp.json()["code"] == "TOTP_REQUIRED"


@pytest.mark.asyncio
async def test_login_with_valid_totp_succeeds(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    secret, _ = await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")

    code = pyotp.TOTP(secret).now()
    resp = await _login(client, "alice@test.local", "LongCorrectHorse123!", totp_code=code)
    assert resp.status_code == 200
    assert resp.json()["access_token"]


@pytest.mark.asyncio
async def test_login_with_invalid_totp_fails(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")

    resp = await _login(client, "alice@test.local", "LongCorrectHorse123!", totp_code="000000")
    assert resp.status_code == 401
    assert resp.json()["code"] == "INVALID_TOTP"


@pytest.mark.asyncio
async def test_login_with_recovery_code_succeeds_and_consumes(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    _secret, codes = await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")
    code = codes[0]

    first = await client.post(
        "/api/auth/login/recovery",
        json={"email": "alice@test.local", "password": "LongCorrectHorse123!", "recovery_code": code},
    )
    assert first.status_code == 200, first.text

    # Re-using the same code must fail.
    second = await client.post(
        "/api/auth/login/recovery",
        json={"email": "alice@test.local", "password": "LongCorrectHorse123!", "recovery_code": code},
    )
    assert second.status_code == 401
    assert second.json()["code"] == "INVALID_RECOVERY"


@pytest.mark.asyncio
async def test_disable_requires_password_and_code(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    secret, codes = await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")

    # Login again with TOTP to get a fresh access token.
    login = await _login(client, "alice@test.local", "LongCorrectHorse123!", totp_code=pyotp.TOTP(secret).now())
    access = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {access}"}

    # Wrong password.
    bad_pw = await client.post(
        "/api/account/2fa/disable",
        headers=headers,
        json={"password": "wrong", "code_or_recovery": codes[0]},
    )
    # 403, not 401: the caller IS signed in, and a 401 would send the SPA's
    # interceptor off to refresh and replay the same wrong password. The
    # throttle and audit behind it are pinned in test_twofa_step_up.py.
    assert bad_pw.status_code == 403
    assert bad_pw.json()["code"] == "INVALID_PASSWORD"

    # Right password + recovery code: works.
    good = await client.post(
        "/api/account/2fa/disable",
        headers=headers,
        json={"password": "LongCorrectHorse123!", "code_or_recovery": codes[0]},
    )
    assert good.status_code == 200, good.text

    # Now login without TOTP works again.
    plain = await _login(client, "alice@test.local", "LongCorrectHorse123!")
    assert plain.status_code == 200


def test_anti_replay_under_concurrency(make_user, db):
    """Wave 1 P1-2 regression. The atomic UPDATE in verify_at_login
    (`WHERE last_used_counter < current_counter`) is what protects
    against same-window code reuse. Two sequential calls with the same
    valid code → exactly one returns True; the second's rowcount=0 →
    False. Pre-fix Python-layer read-check-write would have returned
    True for both in the same 30s window if interleaved before either
    flushed.

    SQLite + StaticPool + asyncio runs cooperatively on one connection,
    so we can't reproduce true thread parallelism here. The invariant
    we test (the atomic UPDATE rejects replay) is the actual protection
    mechanism the fix relies on, regardless of scheduling.
    """
    from datetime import datetime, timezone

    from app.models.user_totp import UserTOTP
    from app.services import totp as totp_svc
    from app.utils.crypto import encrypt_totp_secret

    user = make_user(email="alice@test.local")
    secret = pyotp.random_base32()
    row = UserTOTP(
        user_id=user.id,
        secret_encrypted=encrypt_totp_secret(secret),
        enabled_at=datetime.now(tz=timezone.utc).replace(tzinfo=None),
        last_used_counter=0,
    )
    db.add(row)
    db.commit()
    db.refresh(user)

    code = pyotp.TOTP(secret).now()
    first = totp_svc.verify_at_login(db, user=user, code=code)
    second = totp_svc.verify_at_login(db, user=user, code=code)

    assert first is True
    assert second is False, "same-window replay must be rejected"


def _enabled_totp_row(make_user, db, email: str) -> tuple:
    """Create a user with an enabled UserTOTP row; return (user, secret_b32)."""
    from datetime import datetime, timezone

    from app.models.user_totp import UserTOTP
    from app.utils.crypto import encrypt_totp_secret

    user = make_user(email=email)
    secret = pyotp.random_base32()
    db.add(
        UserTOTP(
            user_id=user.id,
            secret_encrypted=encrypt_totp_secret(secret),
            enabled_at=datetime.now(tz=timezone.utc).replace(tzinfo=None),
            last_used_counter=0,
        )
    )
    db.commit()
    db.refresh(user)
    return user, secret


def test_totp_accepts_code_within_60s_window(make_user, db):
    """v1.5.9: window widened to ±2 steps (±60s) to tolerate mild device clock
    drift. A code generated 2 steps (60s) in the past is still accepted."""
    import time

    from app.services import totp as totp_svc

    user, secret = _enabled_totp_row(make_user, db, "win2@test.local")
    code = pyotp.TOTP(secret).at(int(time.time()) - 60)  # exactly 2 steps back
    assert totp_svc.verify_at_login(db, user=user, code=code) is True


def test_totp_rejects_code_beyond_60s_window(make_user, db):
    """Boundary stays finite: a code 3 steps (90s) away is rejected."""
    import time

    from app.services import totp as totp_svc

    user, secret = _enabled_totp_row(make_user, db, "win3@test.local")
    code = pyotp.TOTP(secret).at(int(time.time()) - 90)  # 3 steps back → out
    assert totp_svc.verify_at_login(db, user=user, code=code) is False


@pytest.mark.asyncio
async def test_status_endpoint_reports_correctly(make_user, client):
    make_user(email="alice@test.local", password="LongCorrectHorse123!")
    login = await _login(client, "alice@test.local", "LongCorrectHorse123!")
    access = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {access}"}

    s1 = await client.get("/api/account/2fa/status", headers=headers)
    assert s1.status_code == 200
    assert s1.json() == {"enabled": False, "enabled_at": None, "recovery_codes_remaining": 0}

    await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")
    s2 = await client.get("/api/account/2fa/status", headers=headers)
    assert s2.status_code == 200
    body = s2.json()
    assert body["enabled"] is True
    assert body["enabled_at"] is not None
    assert body["recovery_codes_remaining"] == 10


@pytest.mark.asyncio
async def test_a_lockout_by_bad_recovery_codes_is_audited_and_mailed(make_user, client, db, monkeypatch):
    """The password and TOTP paths write `account_locked` and send the lockout
    warning when a failure locks the account; bad RECOVERY codes locked it with
    neither, so the owner was shut out with no mail and no lock event."""
    import asyncio

    from app.models.audit_log import AuditEventType, AuditLog
    from app.services import auth as auth_svc
    from app.services import email as email_svc

    user = make_user(email="alice@test.local", password="LongCorrectHorse123!")
    await _enable_totp(client, "alice@test.local", "LongCorrectHorse123!")
    sent: list[str] = []

    async def _record(**kwargs):
        sent.append(kwargs["to"])

    monkeypatch.setattr(email_svc, "send_lockout_warning_email", _record)

    for _ in range(5):  # LOCKOUT_THRESHOLD
        r = await client.post(
            "/api/auth/login/recovery",
            json={"email": "alice@test.local", "password": "LongCorrectHorse123!", "recovery_code": "0000-0000"},
        )
        assert r.status_code == 401
    # The warning goes from a detached task (tests/test_lockout_mail_off_the_request_path.py).
    await asyncio.gather(*auth_svc._lockout_mail_tasks)

    locked = (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type == AuditEventType.account_locked.value,
            AuditLog.target_id == str(user.id),
        )
        .count()
    )
    assert locked == 1
    assert sent == ["alice@test.local"]
