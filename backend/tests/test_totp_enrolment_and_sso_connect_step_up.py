"""Putting a second factor or an SSO identity on an account costs the password,
and the owner is told (owner's call on audit B1-16).

Every other credential change - password, passkey add and remove, 2FA off,
API tokens - asks for the current password. Turning TOTP on and connecting an
SSO identity needed only a live session: a borrowed access token could put the
thief's authenticator on the account (locking its owner out of every password
sign-in) or bind the thief's IdP identity as a permanent way in. Both are
step-up actions now, and both mail the owner.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pyotp
import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import User, UserRole
from app.routers import oidc_connect
from app.services import oidc as oidc_svc
from app.services import totp as totp_svc

from ._oidc_helpers import make_claims, patch_exchange

PW = "LongCorrectHorse123!"
COOKIE = "fh_oidc_connect_state"


def _step_up_failures(db) -> int:
    return db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.step_up_failed.value).count()


# ---- TOTP enrolment --------------------------------------------------------------


@pytest.fixture
async def enrolling(make_user, login_as, client, monkeypatch):
    """A signed-in user half-way through setup: (user, headers, secret, notices)."""
    user = make_user(email="t@test.local", role=UserRole.employee, password=PW)
    token, _ = await login_as("t@test.local", PW)
    headers = {"Authorization": f"Bearer {token}"}
    setup = await client.post("/api/account/2fa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    notices: list[dict] = []

    async def _spy(**kw):
        notices.append(kw)

    monkeypatch.setattr(totp_svc, "send_enabled_notice", _spy)
    return user, headers, setup.json()["secret_b32"], notices


async def _enabled(client, headers) -> bool:
    return (await client.get("/api/account/2fa/status", headers=headers)).json()["enabled"]


@pytest.mark.asyncio
async def test_turning_totp_on_without_the_password_is_refused(client, enrolling):
    _user, headers, secret, notices = enrolling

    r = await client.post("/api/account/2fa/enable", headers=headers, json={"code": pyotp.TOTP(secret).now()})

    assert r.status_code == 422, r.text
    assert await _enabled(client, headers) is False
    assert notices == []


@pytest.mark.asyncio
async def test_turning_totp_on_with_a_wrong_password_is_refused_and_recorded(client, db, enrolling):
    _user, headers, secret, notices = enrolling

    r = await client.post(
        "/api/account/2fa/enable",
        headers=headers,
        json={"code": pyotp.TOTP(secret).now(), "password": "not-the-password"},
    )

    assert (r.status_code, r.json()["code"]) == (403, "INVALID_PASSWORD")
    assert await _enabled(client, headers) is False
    assert _step_up_failures(db) == 1
    assert notices == []


@pytest.mark.asyncio
async def test_turning_totp_on_mails_the_owner(client, enrolling):
    user, headers, secret, notices = enrolling

    r = await client.post(
        "/api/account/2fa/enable", headers=headers, json={"code": pyotp.TOTP(secret).now(), "password": PW}
    )

    assert r.status_code == 200, r.text
    assert await _enabled(client, headers) is True
    assert [(n["to"], n["display_name"]) for n in notices] == [(user.email, user.display_name)]


@pytest.mark.asyncio
async def test_the_notice_is_the_totp_enabled_security_mail(monkeypatch):
    """What `send_enabled_notice` renders and sends. The template itself
    (`totp_enabled`, en + de) lands with the template files."""
    from app.services import email as email_svc

    rendered: list[tuple[str, dict]] = []
    sent: list[dict] = []

    def _render(locale, slug, ctx, **kw):
        rendered.append((slug, ctx))
        return "subject", "body", "<p>html</p>"

    async def _send(**kw):
        sent.append(kw)

    monkeypatch.setattr(email_svc, "render_email", _render)
    monkeypatch.setattr(email_svc, "send_resolved", _send)

    await totp_svc.send_enabled_notice(
        to="t@test.local",
        locale="en",
        display_name="Tina",
        ip_hint=None,
        app_url="https://files.example.com",
        site_timezone="UTC",
    )

    assert rendered == [
        (
            "totp_enabled",
            {
                "display_name": "Tina",
                # No address: "unknown", worded for the reader when the mail is rendered.
                "ip_hint": "unknown",
                "reset_url": "https://files.example.com/forgot-password",
                "_phrases": {"ip_hint": {"key": "unknown", "args": {}}},
            },
        )
    ]
    assert [(s["to"], s["category"]) for s in sent] == [("t@test.local", "totp_enabled")]


# ---- SSO connect -----------------------------------------------------------------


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
async def connecting(make_user, login_as, make_provider, monkeypatch):
    async def _discovery(provider):
        return {
            "issuer": provider.issuer_url,
            "authorization_endpoint": "https://idp.example.com/authorize",
            "token_endpoint": "https://idp.example.com/token",
            "jwks_uri": "https://idp.example.com/jwks",
        }

    store = _StateStore()
    monkeypatch.setattr(oidc_svc, "discovery", _discovery)
    monkeypatch.setattr(oidc_connect, "get_redis", lambda: store, raising=False)
    user = make_user(email="c@test.local", role=UserRole.employee, password=PW)
    token, _ = await login_as("c@test.local", PW)
    return user, {"Authorization": f"Bearer {token}"}, make_provider(), store


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "status"), [(None, 422), ({"password": "not-the-password"}, 403)])
async def test_starting_a_connect_needs_the_password(client, db, connecting, body, status):
    _user, headers, provider, store = connecting

    r = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=headers, json=body)

    assert r.status_code == status, r.text
    assert COOKIE not in r.cookies
    assert store.store == {}, "a refused start leaves no state to claim"
    if status == 403:
        assert r.json()["code"] == "INVALID_PASSWORD"
        assert _step_up_failures(db) == 1


@pytest.mark.asyncio
async def test_a_connect_mails_the_owner_like_an_auto_link_does(client, db, connecting, monkeypatch):
    from app.services import notification as notif_svc

    user, headers, provider, _store = connecting
    dispatched: list[tuple[int, str, str]] = []
    monkeypatch.setattr(
        notif_svc,
        "dispatch",
        lambda db_, *, user, category, payload, **kw: dispatched.append(
            (user.id, category.value, payload["provider_name"])
        ),
    )

    start = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=headers, json={"password": PW})
    assert start.status_code == 200, start.text
    query = parse_qs(urlsplit(start.json()["redirect_url"]).query)
    patch_exchange(monkeypatch, make_claims(provider, sub="idp-c", email="c@test.local", nonce=query["nonce"][0]))
    cookie = start.cookies[COOKIE]
    client.cookies.clear()
    client.cookies.set(COOKIE, cookie)
    r = await client.get(
        f"/api/account/oidc/connect/callback/{provider.id}",
        params={"code": "c0de", "state": query["state"][0]},
        follow_redirects=False,
    )

    assert r.status_code == 302 and "oidc_error" not in r.headers["location"], r.headers.get("location")
    db.expire_all()
    assert db.get(User, user.id).oidc_subject == "idp-c"
    assert dispatched == [(user.id, "oidc_linked", provider.name)]
