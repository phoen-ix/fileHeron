"""Rotating JWT_SECRET signs everyone out, as its runbook says (audit B1-09).

A new secret ends only the access JWTs. A refresh token is matched by its plain
SHA-256, so every browser refreshed straight back in after the rotation - a
stolen cookie included, which is often why the secret is rotated - while the
script's own text promised a forced re-login. The script now revokes every
live refresh token and stamps `sessions_invalidated_at`, in the transaction
that re-keys the ciphertext. API tokens are unkeyed hashes too and are left
alone, as the runbook says.
"""

from __future__ import annotations

import importlib

import pytest

from app.config import settings
from app.models.refresh_token import RefreshToken
from app.models.user import User, UserRole
from app.services import api_token as api_token_svc

PW = "Pass12345678!"


def _rotate(monkeypatch, *argv: str) -> int:
    script = importlib.import_module("scripts.rotate_jwt_secret")
    monkeypatch.setenv("OLD_JWT_SECRET", settings.JWT_SECRET)
    monkeypatch.setenv("NEW_JWT_SECRET", "a-brand-new-jwt-secret-of-sufficient-length-123")
    monkeypatch.setattr("sys.argv", ["rotate_jwt_secret.py", *argv])
    return script.main()


@pytest.fixture
async def signed_in(make_user, login_as, client, db):
    """Two users with live sessions, one with an API token too."""
    u = make_user(email="u@test.local", role=UserRole.employee, password=PW)
    make_user(email="v@test.local", role=UserRole.client, password=PW)
    await login_as("v@test.local", PW)
    await login_as("u@test.local", PW)  # the client's cookie is u's
    _record, api_token = api_token_svc.create_token(db, owner=u, name="ci")
    db.commit()
    assert (await client.post("/api/auth/refresh")).status_code == 200
    return u, api_token


def _live_sessions(db) -> int:
    db.expire_all()
    return db.query(RefreshToken).filter(RefreshToken.revoked_at.is_(None)).count()


@pytest.mark.asyncio
async def test_after_a_rotation_no_session_refreshes(client, db, monkeypatch, signed_in):
    _u, _api_token = signed_in

    assert _rotate(monkeypatch) == 0

    r = await client.post("/api/auth/refresh")
    assert r.status_code == 401, r.text
    assert _live_sessions(db) == 0
    assert all(u.sessions_invalidated_at is not None for u in db.query(User).all())


@pytest.mark.asyncio
async def test_api_tokens_survive_a_rotation(client, db, monkeypatch, signed_in):
    u, api_token = signed_in

    assert _rotate(monkeypatch) == 0

    me = await client.get("/api/account/me", headers={"Authorization": f"Bearer {api_token}"})
    assert me.status_code == 200, me.text
    assert me.json()["id"] == u.id


@pytest.mark.asyncio
async def test_a_dry_run_ends_nothing(client, db, monkeypatch, signed_in):
    before = _live_sessions(db)

    assert _rotate(monkeypatch, "--dry-run") == 0

    assert _live_sessions(db) == before > 0
    assert (await client.post("/api/auth/refresh")).status_code == 200
