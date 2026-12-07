"""The login lock gates the password paths only (owner's call on audit B1-17).

`users.locked_until` is set by wrong passwords, which anyone who knows the
address can type. It refused passkey-only and SSO sign-in too, which never use
the password: an outsider typing five wrong passwords every 15 minutes kept a
passkey or SSO user out for as long as they cared to - the reasoning that
already took the lock off API tokens (L30).

The second-factor step after SSO was bounded only by that lock, so it gets a
per-account window of its own - as many code guesses per lock duration as the
lock allows - or dropping the lock there would have unbounded the code.
"""

from __future__ import annotations

import pyotp
import pytest

from app.config import settings
from app.models.user import User, UserRole
from app.services import jwt_session, settings_registry
from app.services import settings as settings_svc

# Captured at import time, before conftest's autouse fixture neutralises them.
from app.services.rate_limit import check_user_allowed as _real_check_user_allowed
from app.services.rate_limit import reset_user_window as _real_reset_user_window

from ._webauthn_helpers import SoftPasskey, install_challenge_store

PW = "Pass12345678!"


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, int] = {}

    def incr(self, key):
        self.store[key] = int(self.store.get(key, 0)) + 1
        return self.store[key]

    def expire(self, key, _sec, nx=False):
        return key in self.store

    def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def real_window(monkeypatch):
    from app.services import rate_limit as rl

    monkeypatch.setattr(rl, "check_user_allowed", _real_check_user_allowed)
    monkeypatch.setattr(rl, "reset_user_window", _real_reset_user_window)
    fake = _FakeRedis()
    monkeypatch.setattr(rl, "get_redis", lambda: fake)
    with rl._local_lock:
        rl._local_windows.clear()
    yield
    with rl._local_lock:
        rl._local_windows.clear()


async def _locked_by_a_stranger(client, db, email: str) -> None:
    for _ in range(settings_registry.effective(db, settings_registry.K.LOCKOUT_THRESHOLD)):
        await client.post("/api/auth/login", json={"email": email, "password": "not-the-password"})
    r = await client.post("/api/auth/login", json={"email": email, "password": PW})
    assert (r.status_code, r.json()["code"]) == (423, "ACCOUNT_LOCKED"), "the password door is locked"


async def _with_totp(client, make_user, login_as, email: str) -> tuple[User, str]:
    u = make_user(email=email, role=UserRole.client, password=PW)
    token, _ = await login_as(email, PW)
    headers = {"Authorization": f"Bearer {token}"}
    secret = (await client.post("/api/account/2fa/setup", headers=headers)).json()["secret_b32"]
    enable = await client.post(
        "/api/account/2fa/enable", headers=headers, json={"code": pyotp.TOTP(secret).now(), "password": PW}
    )
    assert enable.status_code == 200, enable.text
    client.cookies.clear()
    return u, secret


async def _complete(client, user_id: int, via: str, code: str):
    pending = jwt_session.create_pending_2fa_token(user_id, settings, via=via)
    return await client.post("/api/auth/2fa/complete", json={"pending_token": pending, "totp_code": code})


# ---- passkey ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_passkey_alone_signs_in_an_account_a_stranger_locked(db, client, make_user, monkeypatch):
    install_challenge_store(monkeypatch)
    u = make_user(email="pk@test.local", role=UserRole.client, password=PW)
    pk = SoftPasskey(u.id)
    pk.store(db, u.id)
    settings_svc.set_value(db, key=settings_svc.Keys.PASSKEY_SIGNIN, value="true", actor=None)
    db.commit()
    await _locked_by_a_stranger(client, db, "pk@test.local")

    begin = await client.post("/api/auth/passkey/begin")
    r = await client.post(
        "/api/auth/passkey/complete",
        json={"session": begin.json()["session"], "credential": pk.assertion(begin.json()["options"])},
    )

    assert r.status_code == 200, r.text
    assert r.json()["access_token"]


@pytest.mark.asyncio
async def test_password_plus_passkey_is_a_password_path_and_stays_locked(db, client, make_user, monkeypatch):
    install_challenge_store(monkeypatch)
    u = make_user(email="pw@test.local", role=UserRole.client, password=PW)
    SoftPasskey(u.id).store(db, u.id)
    await _locked_by_a_stranger(client, db, "pw@test.local")

    r = await client.post("/api/auth/webauthn/begin", json={"email": "pw@test.local", "password": PW})

    assert (r.status_code, r.json()["code"]) == (423, "ACCOUNT_LOCKED")


# ---- the code step after a first factor ------------------------------------------


@pytest.mark.asyncio
async def test_a_pending_sign_in_that_began_with_the_password_stays_locked(db, client, make_user, login_as):
    u, secret = await _with_totp(client, make_user, login_as, "pend@test.local")
    await _locked_by_a_stranger(client, db, "pend@test.local")

    r = await _complete(client, u.id, "webauthn", pyotp.TOTP(secret).now())

    assert (r.status_code, r.json()["code"]) == (423, "ACCOUNT_LOCKED")


@pytest.mark.asyncio
async def test_an_sso_sign_in_finishes_its_code_step_while_locked(db, client, make_user, login_as, real_window):
    u, secret = await _with_totp(client, make_user, login_as, "sso@test.local")
    await _locked_by_a_stranger(client, db, "sso@test.local")

    r = await _complete(client, u.id, "oidc", pyotp.TOTP(secret).now())

    assert r.status_code == 200, r.text
    assert r.json()["access_token"]


@pytest.mark.asyncio
async def test_the_sso_code_step_is_bounded_per_account(db, client, make_user, login_as, real_window):
    u, secret = await _with_totp(client, make_user, login_as, "bound@test.local")
    limit = settings_registry.effective(db, settings_registry.K.LOCKOUT_THRESHOLD)
    for _ in range(limit):
        wrong = await _complete(client, u.id, "oidc", "000000")
        assert (wrong.status_code, wrong.json()["code"]) == (401, "INVALID_TOTP")

    r = await _complete(client, u.id, "oidc", pyotp.TOTP(secret).now())

    assert (r.status_code, r.json()["code"]) == (429, "RATE_LIMITED"), "even the right code, once spent"


@pytest.mark.asyncio
async def test_a_finished_sso_sign_in_clears_the_window(db, client, make_user, login_as, real_window):
    u, secret = await _with_totp(client, make_user, login_as, "clear@test.local")
    limit = settings_registry.effective(db, settings_registry.K.LOCKOUT_THRESHOLD)
    for _ in range(limit - 1):
        await _complete(client, u.id, "oidc", "000000")
    ok = await _complete(client, u.id, "oidc", pyotp.TOTP(secret).now())
    assert ok.status_code == 200, ok.text

    # With the window still at `limit`, this would be the 429 above.
    again = await _complete(client, u.id, "oidc", "000000")

    assert (again.status_code, again.json()["code"]) == (401, "INVALID_TOTP")
