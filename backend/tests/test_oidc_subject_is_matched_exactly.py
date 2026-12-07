"""An SSO sign-in finds the account linked to EXACTLY its subject.

`users.oidc_subject` had no collation of its own, so on MariaDB it compared
under utf8mb4_unicode_ci: case- and accent-insensitive, and PAD SPACE. OIDC Core
says `sub` is case-sensitive. Where the IdP's subject is a username or an
address (Authentik's subject modes), signing up there as `Alice` and signing in
by SSO returned the account linked as `alice` - a full session when it has no
second factor. The column is utf8mb4_bin now (migration 202612060001), and the
callback re-checks in Python, because PAD SPACE survives the binary collation.

SQLite compares binary, so this module builds its schema with the subject
column collated the way MariaDB compares it: NOCASE for the old default,
RTRIM for the PAD SPACE that utf8mb4_bin keeps.
"""

from __future__ import annotations

import pytest
from sqlalchemy import String, create_engine, event
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.user import User, UserRole

from ._oidc_helpers import sso_sign_in

_LOOKALIKE = {"NOCASE": "ALICE-SUB", "RTRIM": "alice-sub  "}


@pytest.fixture(params=sorted(_LOOKALIKE))
def collation(request):
    return request.param


@pytest.fixture
def engine(collation):
    """conftest's engine, with `users.oidc_subject` compared as MariaDB would."""
    column = User.__table__.c.oidc_subject
    declared = column.type
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(eng, "connect")
    def _fk_pragma(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    column.type = String(255, collation=collation)
    try:
        Base.metadata.create_all(eng)
    finally:
        column.type = declared
    yield eng
    eng.dispose()


@pytest.fixture
def alice(db, make_user, make_provider):
    provider = make_provider()
    user = make_user(email="alice@test.local", role=UserRole.client)
    user.oidc_provider_id = provider.id
    user.oidc_subject = "alice-sub"
    db.commit()
    return user, provider


def _outcome(response) -> str:
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    return location.split("oidc_error=", 1)[1] if "oidc_error=" in location else "signed_in"


@pytest.mark.asyncio
async def test_control_the_harness_folds_like_mariadb(db, alice, collation):
    """Without this the tests below could pass on a schema that never folded."""
    found = db.query(User).filter(User.oidc_subject == _LOOKALIKE[collation]).one_or_none()
    assert found is not None and found.id == alice[0].id


@pytest.mark.asyncio
async def test_control_the_linked_subject_still_signs_in(client, monkeypatch, alice):
    _user, provider = alice
    r = await sso_sign_in(client, monkeypatch, provider, sub="alice-sub", email="alice@test.local")
    assert _outcome(r) == "signed_in"
    assert "fh_refresh" in r.cookies


@pytest.mark.asyncio
async def test_a_lookalike_subject_does_not_sign_in_as_the_linked_account(client, monkeypatch, alice, collation):
    _user, provider = alice
    r = await sso_sign_in(client, monkeypatch, provider, sub=_LOOKALIKE[collation], email="mallory@test.local")
    assert _outcome(r) == "OIDC_NO_ACCOUNT"
    assert "fh_refresh" not in r.cookies


@pytest.mark.asyncio
async def test_a_lookalike_cannot_be_auto_linked_beside_the_subject_it_folds_onto(
    client, db, monkeypatch, make_user, alice, collation
):
    """The unique key folds the same way the lookup does, so binding the
    lookalike to another client would collide with the linked row: refused
    cleanly, never a 500 from the flush."""
    linked, provider = alice
    bob = make_user(email="bob@test.local", role=UserRole.client)

    r = await sso_sign_in(client, monkeypatch, provider, sub=_LOOKALIKE[collation], email="bob@test.local")
    assert _outcome(r) == "OIDC_SUBJECT_TAKEN"

    db.expire_all()
    assert db.get(User, bob.id).oidc_subject is None
    assert db.get(User, linked.id).oidc_subject == "alice-sub"
