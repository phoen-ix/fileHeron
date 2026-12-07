"""The SSO connect cookie stands in for the session, so it dies with it - and once.

The callback is a top-level redirect from the IdP with no Bearer: the signed
`fh_oidc_connect_state` cookie alone names the account an identity is bound to.
It carried no issue time, so "Sign out all other sessions" or a password change
left a cookie minted by a stolen access token able to bind an IdP identity to
the account; nothing recorded it server-side, and it was deleted only on
success, so it could be retried after a failure and replayed after a success
until JWT_SECRET changed. It now carries its issue time (checked against the
revocation mark and the state TTL), its state is claimed once in Redis, and
every outcome of a callback that names that state deletes it. A callback for
another state or provider leaves both alone: deleting the cookie there let a
forged callback fail the user's real connect.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.models.user import User, UserRole
from app.routers import oidc_connect
from app.services import jwt_session
from app.services import oidc as oidc_svc
from app.utils import signed_token
from app.utils.timeutil import utc_now

from ._oidc_helpers import make_claims, patch_exchange

PW = "LongCorrectHorse123!"
COOKIE = "fh_oidc_connect_state"


class _FakeRedis:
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
def idp(monkeypatch):
    async def _discovery(provider):
        return {
            "issuer": provider.issuer_url,
            "authorization_endpoint": "https://idp.example.com/authorize",
            "token_endpoint": "https://idp.example.com/token",
            "jwks_uri": "https://idp.example.com/jwks",
        }

    fake = _FakeRedis()
    monkeypatch.setattr(oidc_svc, "discovery", _discovery)
    # raising=False: the module had no Redis at all before the state was claimed.
    monkeypatch.setattr(oidc_connect, "get_redis", lambda: fake, raising=False)
    return fake


@pytest.fixture
async def staff(make_user, login_as, make_provider):
    user = make_user(email="hannah@test.local", password=PW, role=UserRole.employee)
    token, _ = await login_as("hannah@test.local", PW)
    return user, {"Authorization": f"Bearer {token}"}, make_provider()


async def _start(client, provider, headers) -> tuple[str, str, str]:
    r = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=headers, json={"password": PW})
    assert r.status_code == 200, r.text
    query = parse_qs(urlsplit(r.json()["redirect_url"]).query)
    return query["state"][0], query["nonce"][0], r.cookies[COOKIE]


async def _callback(client, monkeypatch, provider, *, state, nonce, cookie, sub, email="hannah@test.local"):
    patch_exchange(monkeypatch, make_claims(provider, sub=sub, email=email, nonce=nonce))
    client.cookies.clear()
    client.cookies.set(COOKIE, cookie)
    return await client.get(
        f"/api/account/oidc/connect/callback/{provider.id}",
        params={"code": "c0de", "state": state},
        follow_redirects=False,
    )


def _outcome(response) -> str:
    assert response.status_code == 302, response.text
    query = parse_qs(urlsplit(response.headers["location"]).query)
    return query.get("oidc_error", ["connected"])[0]


def _cookie_cleared(response) -> bool:
    return any(h.startswith(f"{COOKIE}=") and "Max-Age=0" in h for h in response.headers.get_list("set-cookie"))


def _subject(db, user) -> str | None:
    db.expire_all()
    return db.get(User, user.id).oidc_subject


@pytest.mark.asyncio
async def test_control_a_fresh_connect_binds_and_clears_the_cookie(client, db, monkeypatch, idp, staff):
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)

    r = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-hannah")
    assert _outcome(r) == "connected"
    assert _cookie_cleared(r)
    assert _subject(db, user) == "idp-hannah"


@pytest.mark.asyncio
async def test_a_sign_out_everywhere_kills_a_connect_already_started(client, db, monkeypatch, idp, staff):
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)

    jwt_session.revoke_all_user_refresh_tokens(db, user.id)
    # Ahead of the cookie's second, as the other revocation tests do: a cookie
    # minted in the revoke's own second deliberately survives (`<`, not `<=`).
    db.get(User, user.id).sessions_invalidated_at = utc_now() + timedelta(seconds=2)
    db.commit()

    r = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-mallory")
    assert _outcome(r) == "OIDC_STATE_MISMATCH"
    assert _cookie_cleared(r)
    assert _subject(db, user) is None


@pytest.mark.asyncio
async def test_a_failed_callback_spends_the_cookie(client, db, monkeypatch, idp, staff):
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)

    first = await _callback(
        client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-x", email="other@test.local"
    )
    assert _outcome(first) == "OIDC_EMAIL_MISMATCH"
    assert _cookie_cleared(first), "an error redirect left the cookie live"

    retry = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-x")
    assert _outcome(retry) == "OIDC_STATE_MISMATCH"
    assert _subject(db, user) is None


@pytest.mark.asyncio
async def test_a_replay_after_success_cannot_rebind(client, db, monkeypatch, idp, staff):
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)
    ok = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-hannah")
    assert _outcome(ok) == "connected"

    replay = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-mallory")
    assert _outcome(replay) == "OIDC_STATE_MISMATCH"
    assert _subject(db, user) == "idp-hannah"


@pytest.mark.asyncio
async def test_a_cookie_past_the_state_ttl_is_refused(client, db, monkeypatch, idp, staff):
    """The browser's max-age was the only expiry: the payload had no time in it."""
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)
    later = signed_token.now_epoch() + oidc_svc.STATE_TTL_SEC + 5
    monkeypatch.setattr(signed_token, "now_epoch", lambda: later)

    r = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-hannah")
    assert _outcome(r) == "OIDC_STATE_MISMATCH"
    assert _subject(db, user) is None


@pytest.mark.asyncio
async def test_a_state_store_outage_fails_closed(client, db, monkeypatch, idp, staff):
    """Without Redis nothing can be claimed, so nothing is bound."""
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)

    def _down():
        raise ConnectionError("redis down")

    monkeypatch.setattr(oidc_connect, "get_redis", _down)
    r = await _callback(client, monkeypatch, provider, state=state, nonce=nonce, cookie=cookie, sub="idp-hannah")
    assert _outcome(r) == "OIDC_STATE_MISMATCH"
    assert _subject(db, user) is None


async def _return_from_idp(client, monkeypatch, provider, *, state, nonce, sub, path_provider_id=None):
    """A callback carrying the browser's own jar: whatever the previous response
    set or deleted is what this request sends."""
    patch_exchange(monkeypatch, make_claims(provider, sub=sub, email="hannah@test.local", nonce=nonce))
    return await client.get(
        f"/api/account/oidc/connect/callback/{path_provider_id or provider.id}",
        params={"code": "c0de", "state": state},
        follow_redirects=False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("forged", ["another-state", "another-provider"])
async def test_a_foreign_callback_leaves_the_connect_in_flight_alone(client, db, monkeypatch, idp, staff, forged):
    """A forged top-level GET to the callback (the Lax cookie rides along) or a
    second tab's stale return names a state or provider this cookie is not for.
    It must neither claim the state nor delete the cookie: either one fails the
    real IdP return with OIDC_STATE_MISMATCH."""
    user, headers, provider = staff
    state, nonce, _cookie = await _start(client, provider, headers)

    if forged == "another-state":
        r = await _return_from_idp(client, monkeypatch, provider, state="not-it", nonce=nonce, sub="idp-x")
    else:
        r = await _return_from_idp(
            client, monkeypatch, provider, state=state, nonce=nonce, sub="idp-x", path_provider_id="another-provider"
        )
    assert _outcome(r) == "OIDC_STATE_MISMATCH"
    assert not _cookie_cleared(r), "a callback for another connect deleted this one's cookie"

    real = await _return_from_idp(client, monkeypatch, provider, state=state, nonce=nonce, sub="idp-hannah")
    assert _outcome(real) == "connected"
    assert _subject(db, user) == "idp-hannah"


@pytest.mark.asyncio
async def test_an_unusable_cookie_is_deleted(client, db, monkeypatch, idp, staff):
    """Control: a cookie that fails its signature belongs to no connect, so it goes."""
    user, headers, provider = staff
    state, nonce, cookie = await _start(client, provider, headers)

    r = await _callback(
        client,
        monkeypatch,
        provider,
        state=state,
        nonce=nonce,
        cookie=cookie[:-1] + ("A" if cookie[-1] != "A" else "B"),
        sub="idp-x",
    )
    assert _outcome(r) == "OIDC_STATE_MISMATCH"
    assert _cookie_cleared(r)
    assert _subject(db, user) is None
