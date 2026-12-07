"""Only an http(s) authorization endpoint ever leaves this server.

`build_authorize_url` returned the discovery document's authorization_endpoint
verbatim. The token endpoint is checked because a malicious discovery document
is in the threat model; this one was not, so an IdP serving `javascript:...`
got it into connect/start's `redirect_url`, which the account page assigns to
`location.href` - script in this origin. The rule is the token endpoint's:
https, plain http only under OIDC_ALLOW_INSECURE_HTTP. No address check: the
server never fetches this URL, the browser opens it, and the e2e IdP's sign-in
page is on the runner's localhost.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import settings
from app.models.user import UserRole
from app.routers import oidc_connect
from app.services import oidc as oidc_svc

PW = "LongCorrectHorse123!"


class _StateStore:
    """Where connect/start records the state its callback will claim."""

    def __init__(self) -> None:
        self.keys: set[str] = set()

    def set(self, key, value, ex=None):
        self.keys.add(key)
        return True


@pytest.fixture
def served(monkeypatch):
    """A discovery document whose authorization_endpoint the test picks."""
    doc = SimpleNamespace(url="", store=_StateStore())

    async def _discovery(provider):
        return {"issuer": provider.issuer_url, "authorization_endpoint": doc.url}

    monkeypatch.setattr(oidc_svc, "discovery", _discovery)
    monkeypatch.setattr(oidc_connect, "get_redis", lambda: doc.store, raising=False)
    return doc


@pytest.fixture
async def signed_in(make_user, login_as):
    make_user(email="hannah@test.local", password=PW, role=UserRole.employee)
    token, _ = await login_as("hannah@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


_HOSTILE = [
    "javascript:fetch('/api/auth/refresh',{method:'POST'})//",
    "JavaScript:alert(1)//",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "//idp.example.com/authorize",
    "https:///authorize",
    "http://idp.example.com/authorize",
    # A malformed bracketed host makes urlsplit RAISE: the start answered 500,
    # not the 503 every other unusable endpoint gets.
    "https://[idp/authorize",
    "https://[x]/authorize",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", _HOSTILE)
async def test_connect_start_refuses_it(url, client, make_provider, served, signed_in):
    provider = make_provider()
    served.url = url

    r = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=signed_in, json={"password": PW})
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "OIDC_BAD_DISCOVERY"
    assert "redirect_url" not in r.json()
    assert "fh_oidc_connect_state" not in r.cookies
    assert served.store.keys == set(), "a refused start must leave no state to claim"


@pytest.mark.asyncio
@pytest.mark.parametrize("url", _HOSTILE[:3])
async def test_login_start_refuses_it(url, client, make_provider, served):
    provider = make_provider()
    served.url = url

    r = await client.get(f"/api/auth/oidc/start/{provider.id}", follow_redirects=False)
    # Back to the login page with the code - never on to the hostile address.
    assert r.status_code == 302, r.text
    assert r.headers["location"].endswith("/login?oidc_error=OIDC_BAD_DISCOVERY")
    assert oidc_svc.STATE_COOKIE not in r.cookies


@pytest.mark.asyncio
async def test_control_https_goes_through(client, make_provider, served, signed_in):
    provider = make_provider()
    served.url = "https://idp.example.com/application/o/authorize/"

    r = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=signed_in, json={"password": PW})
    assert r.status_code == 200, r.text
    assert r.json()["redirect_url"].startswith("https://idp.example.com/application/o/authorize/?response_type=code")
    assert len(served.store.keys) == 1


@pytest.mark.asyncio
async def test_plain_http_is_allowed_only_under_the_opt_out(client, make_provider, served, signed_in, monkeypatch):
    """The e2e stack's stand-in IdP: the backend reaches it inside the compose
    network, the browser opens its sign-in form on the runner's loopback."""
    provider = make_provider()
    served.url = "http://localhost:8084/authorize"
    monkeypatch.setattr(settings, "OIDC_ALLOW_INSECURE_HTTP", True)

    r = await client.post(f"/api/account/oidc/connect/start/{provider.id}", headers=signed_in, json={"password": PW})
    assert r.status_code == 200, r.text
    assert r.json()["redirect_url"].startswith("http://localhost:8084/authorize?")
