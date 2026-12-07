"""The browser-facing OIDC routes answer with a redirect into the SPA, never a
raw JSON body at an /api/ URL (audit B1-11).

An IdP that hands over no code - the user pressed Cancel, or refused consent -
redirects back with `error` and no `code` (RFC 6749 §4.1.2.1). `code` and
`state` were required query parameters, so that return failed validation and
the browser was shown FastAPI's 422 body. `/start` was unwrapped: a provider
switched off, or a discovery outage, was a JSON error in the address bar.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from app.models.user import UserRole
from app.routers import oidc_connect
from app.services import oidc as oidc_svc

PW = "LongCorrectHorse123!"
COOKIE = "fh_oidc_connect_state"


def _landing(r) -> tuple[str, str]:
    """(SPA path, oidc_error) of a redirect - 302 or the test fails."""
    assert r.status_code == 302, r.text
    url = urlsplit(r.headers["location"])
    return url.path, parse_qs(url.query).get("oidc_error", [""])[0]


# ---- sign-in -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cancelled_sign_in_lands_on_the_login_page(client, make_provider):
    p = make_provider()
    client.cookies.set(oidc_svc.STATE_COOKIE, f"{'s' * 24}::{p.id}::{'n' * 24}")

    r = await client.get(
        f"/api/auth/oidc/callback/{p.id}",
        params={"error": "access_denied", "state": "s" * 24},
        follow_redirects=False,
    )

    assert _landing(r) == ("/login", "OIDC_DENIED")


@pytest.mark.asyncio
async def test_an_error_return_for_another_state_is_a_mismatch(client, make_provider):
    p = make_provider()
    client.cookies.set(oidc_svc.STATE_COOKIE, f"{'s' * 24}::{p.id}::{'n' * 24}")

    r = await client.get(
        f"/api/auth/oidc/callback/{p.id}",
        params={"error": "access_denied", "state": "x" * 24},
        follow_redirects=False,
    )

    assert _landing(r) == ("/login", "OIDC_STATE_MISMATCH")


@pytest.mark.asyncio
async def test_a_bare_callback_lands_on_the_login_page(client, make_provider):
    p = make_provider()

    r = await client.get(f"/api/auth/oidc/callback/{p.id}", follow_redirects=False)

    assert _landing(r) == ("/login", "OIDC_STATE_MISMATCH")


@pytest.mark.asyncio
async def test_starting_with_a_switched_off_provider_lands_on_the_login_page(client, db, make_provider):
    p = make_provider()
    p.enabled = False
    db.commit()

    r = await client.get(f"/api/auth/oidc/start/{p.id}", follow_redirects=False)

    assert _landing(r) == ("/login", "OIDC_PROVIDER_DISABLED")
    assert oidc_svc.STATE_COOKIE not in r.cookies


# ---- connect from the account page -----------------------------------------------


class _StateStore:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def getdel(self, key):
        return self.store.pop(key, None)


@pytest.fixture
async def started(client, make_user, login_as, make_provider, monkeypatch):
    """A connect begun from the account page: (provider, state, cookie, store)."""

    async def _discovery(provider):
        return {"issuer": provider.issuer_url, "authorization_endpoint": "https://idp.example.com/authorize"}

    store = _StateStore()
    monkeypatch.setattr(oidc_svc, "discovery", _discovery)
    monkeypatch.setattr(oidc_connect, "get_redis", lambda: store, raising=False)
    make_user(email="c@test.local", role=UserRole.employee, password=PW)
    token, _ = await login_as("c@test.local", PW)
    p = make_provider()
    r = await client.post(
        f"/api/account/oidc/connect/start/{p.id}", headers={"Authorization": f"Bearer {token}"}, json={"password": PW}
    )
    assert r.status_code == 200, r.text
    state = parse_qs(urlsplit(r.json()["redirect_url"]).query)["state"][0]
    return p, state, r.cookies[COOKIE], store


async def _connect_callback(client, provider, cookie, **params):
    client.cookies.clear()
    if cookie:
        client.cookies.set(COOKIE, cookie)
    return await client.get(f"/api/account/oidc/connect/callback/{provider.id}", params=params, follow_redirects=False)


@pytest.mark.asyncio
async def test_a_cancelled_connect_lands_on_the_account_page_and_ends(client, started):
    p, state, cookie, store = started

    r = await _connect_callback(client, p, cookie, error="access_denied", state=state)

    assert _landing(r) == ("/account", "OIDC_DENIED")
    assert any(h.startswith(f"{COOKIE}=") and "Max-Age=0" in h for h in r.headers.get_list("set-cookie"))
    assert store.store == {}, "the cancelled connect's state is spent"
    replay = await _connect_callback(client, p, cookie, code="c0de", state=state)
    assert _landing(replay) == ("/account", "OIDC_STATE_MISMATCH")


@pytest.mark.asyncio
async def test_an_error_return_for_another_state_leaves_the_connect_in_flight(client, started):
    p, state, cookie, store = started

    r = await _connect_callback(client, p, cookie, error="access_denied", state="forged")

    assert _landing(r) == ("/account", "OIDC_STATE_MISMATCH")
    assert len(store.store) == 1, "a forged return must not burn a connect in flight"


@pytest.mark.asyncio
async def test_a_bare_connect_callback_lands_on_the_account_page(client, make_provider):
    p = make_provider()

    r = await _connect_callback(client, p, None)

    assert _landing(r) == ("/account", "OIDC_STATE_MISMATCH")
