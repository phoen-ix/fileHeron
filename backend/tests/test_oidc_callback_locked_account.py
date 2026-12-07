"""A password lockout does not refuse SSO sign-in (owner's call, audit B1-17).

`users.locked_until` is set by wrong passwords, which anyone who knows the
address can type; SSO uses no password. The callback refused a locked account,
so an outsider typing five wrong passwords every 15 minutes kept an SSO user out
of the product for as long as they cared to - the reasoning that already took
the lock off API tokens (L30). The lock now gates the password paths only.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models.user import User, UserRole
from app.services import oidc as oidc_svc
from app.utils.timeutil import utc_now

from ._oidc_helpers import install_jwks_mock, make_claims, patch_exchange


async def _callback(client, monkeypatch, provider, *, sub, email):
    state, nonce = "s" * 24, "n" * 24
    install_jwks_mock(monkeypatch)
    patch_exchange(monkeypatch, make_claims(provider, sub=sub, email=email, nonce=nonce))
    oidc_svc.reset_discovery_cache()
    client.cookies.set(oidc_svc.STATE_COOKIE, f"{state}::{provider.id}::{nonce}")
    return await client.get(
        f"/api/auth/oidc/callback/{provider.id}",
        params={"code": "abc", "state": state},
        follow_redirects=False,
    )


async def _locked_out_by_a_stranger(client, email: str) -> None:
    for _ in range(5):
        r = await client.post("/api/auth/login", json={"email": email, "password": "not-the-password"})
        assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_a_linked_account_locked_by_wrong_passwords_still_signs_in_by_sso(
    db, client, monkeypatch, make_provider, make_user
):
    p = make_provider()
    u = make_user(email="locked@example.com", role=UserRole.client)
    u.oidc_provider_id, u.oidc_subject = p.id, "sub-locked"
    db.commit()
    await _locked_out_by_a_stranger(client, "locked@example.com")
    db.expire_all()
    assert db.query(User).filter(User.id == u.id).one().locked_until > utc_now()

    r = await _callback(client, monkeypatch, p, sub="sub-locked", email="locked@example.com")

    assert r.status_code == 302, r.text
    assert "oidc_error" not in r.headers["location"], r.headers["location"]
    assert "fh_refresh=" in r.headers.get("set-cookie", "")
    db.expire_all()
    assert db.query(User).filter(User.id == u.id).one().last_login_at is not None


@pytest.mark.asyncio
async def test_a_locked_client_is_still_auto_linked(db, client, monkeypatch, make_provider, make_user):
    p = make_provider()
    u = make_user(email="fresh@example.com", role=UserRole.client)
    u.locked_until = utc_now() + timedelta(minutes=10)
    db.commit()

    r = await _callback(client, monkeypatch, p, sub="sub-fresh", email="fresh@example.com")

    assert r.status_code == 302, r.text
    assert "oidc_error" not in r.headers["location"], r.headers["location"]
    db.expire_all()
    assert db.query(User).filter(User.id == u.id).one().oidc_subject == "sub-fresh"


@pytest.mark.asyncio
async def test_the_password_door_stays_locked(db, client, make_user):
    make_user(email="still@example.com", password="CorrectHorse12345!", role=UserRole.client)
    await _locked_out_by_a_stranger(client, "still@example.com")

    r = await client.post("/api/auth/login", json={"email": "still@example.com", "password": "CorrectHorse12345!"})

    assert (r.status_code, r.json()["code"]) == (423, "ACCOUNT_LOCKED")
