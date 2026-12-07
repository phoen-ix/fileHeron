"""One account-password length for every schema that sets or checks one (audit B1-15).

The setup wizard accepted up to 512 characters while sign-in took 256, so a
first admin with a 300-character passphrase was created, setup sealed, and
every sign-in then answered 422 - with no other admin to reset it. The three
passkey routes capped at 255, so a 256-character password could set itself
everywhere and then never add a passkey. `schemas.auth.PASSWORD_MAX` is the one
number now: a field that SETS an account password uses exactly it; a field
that CHECKS one may be wider (the 512-character step-up gates), never narrower.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil

import pytest
from annotated_types import MaxLen, MinLen
from pydantic import BaseModel

import app.schemas
from app.models.user import UserRole
from app.schemas.auth import PASSWORD_MAX

_NAMES = {"password", "current_password", "new_password", "confirm_password"}

# Fields with those names that are NOT the caller's account password.
_NOT_ACCOUNT_PASSWORDS = {
    ("share", "password"),  # a share's link password
    ("public_link", "password"),  # a public link's password
    ("email_settings", "password"),  # the SMTP server's password
    ("imap_settings", "password"),  # the IMAP mailbox's password
}


def _account_password_fields() -> list[tuple[str, int | None, int | None]]:
    """(where, min_length, max_length) for every account-password field."""
    out: list[tuple[str, int | None, int | None]] = []
    for info in pkgutil.iter_modules(app.schemas.__path__):
        module = importlib.import_module(f"app.schemas.{info.name}")
        for cls_name, cls in inspect.getmembers(module, inspect.isclass):
            if not issubclass(cls, BaseModel) or cls.__module__ != module.__name__:
                continue
            for name, field in cls.model_fields.items():
                if name not in _NAMES or (info.name, name) in _NOT_ACCOUNT_PASSWORDS:
                    continue
                lo = next((m.min_length for m in field.metadata if isinstance(m, MinLen)), None)
                hi = next((m.max_length for m in field.metadata if isinstance(m, MaxLen)), None)
                out.append((f"{info.name}.{cls_name}.{name}", lo, hi))
    return out


def test_the_scan_sees_the_fields_it_is_about():
    where = {w for w, _, _ in _account_password_fields()}
    assert {
        "setup.CompleteSetupRequest.password",
        "auth.LoginRequest.password",
        "webauthn.WebAuthnRegisterBeginRequest.password",
        "webauthn.WebAuthnDeleteRequest.password",
        "webauthn.WebAuthnAuthBeginRequest.password",
    } <= where, where


def test_every_field_that_sets_a_password_uses_the_one_maximum():
    setters = [(w, hi) for w, lo, hi in _account_password_fields() if (lo or 0) >= 12]
    assert len(setters) >= 5, setters
    wrong = [(w, hi) for w, hi in setters if hi != PASSWORD_MAX]
    assert not wrong, f"set fields must cap at PASSWORD_MAX={PASSWORD_MAX}: {wrong}"


def test_no_field_that_checks_a_password_is_narrower_than_the_set_paths():
    checkers = [(w, hi) for w, lo, hi in _account_password_fields() if (lo or 0) < 12]
    narrow = [(w, hi) for w, hi in checkers if hi is None or hi < PASSWORD_MAX]
    assert not narrow, f"a password every set path accepts must pass these too: {narrow}"


@pytest.mark.asyncio
async def test_setup_refuses_a_password_sign_in_would_refuse(client, db):
    r = await client.post(
        "/api/setup/admin",
        json={"email": "first@test.local", "password": "x" * (PASSWORD_MAX + 1), "display_name": "First"},
    )
    assert r.status_code == 422, r.text
    from app.models.user import User

    assert db.query(User).count() == 0, "setup must not seal with an admin who cannot sign in"


@pytest.mark.asyncio
async def test_a_longest_allowed_password_reaches_the_passkey_routes(client, make_user, login_as, monkeypatch):
    from app.services import webauthn as webauthn_svc

    pw = "Ab1!" * (PASSWORD_MAX // 4)
    assert len(pw) == PASSWORD_MAX
    make_user(email="long@test.local", role=UserRole.client, password=pw)
    token, _ = await login_as("long@test.local", pw)

    async def _fake_begin(db_, *, user):
        return {"challenge": "c"}

    monkeypatch.setattr(webauthn_svc, "register_begin", _fake_begin)

    r = await client.post(
        "/api/account/webauthn/register/begin",
        json={"password": pw},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
