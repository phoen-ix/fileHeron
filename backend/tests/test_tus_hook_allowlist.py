"""TUS_HOOK_ALLOWED_IPS follows tusd by NAME (audit 2026-12, I1-08).

The docs recommended tusd's own address, and on the compose network that
address changes whenever the container is recreated - any tusd pin bump through
the updater's infra sync - while the unpinned network may come back on another
subnet after `docker compose down`. Every resumable upload then answered 403
TUS_HOOK_FORBIDDEN until someone read the log. `tusd`, the service name, is
resolved on every hook, so the allowlist moves with the container.

Asked at the route, with the peer the ASGI transport reports and Docker's DNS
stood in for by a resolver table.
"""

from __future__ import annotations

import socket

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings

TUSD_NOW, TUSD_AFTER_RECREATE, STRANGER = "172.18.0.7", "172.18.0.9", "172.18.0.23"


@pytest.fixture
def dns(monkeypatch):
    """name -> addresses, as the embedded resolver would answer right now."""
    table: dict[str, list[str]] = {}
    real = socket.getaddrinfo

    def fake(host, *args, **kwargs):
        if host in table:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in table[host]]
        if any(c.isalpha() for c in str(host)):
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    return table


async def _hook_from(app, peer: str):
    # `{}` names no hook type: a reached hook answers 200 and changes nothing.
    transport = ASGITransport(app=app, client=(peer, 40000))
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        return await ac.post("/api/internal/tus-hooks", json={})


@pytest.mark.asyncio
async def test_the_service_name_follows_tusd_across_a_recreate(app_with_db, monkeypatch, dns):
    monkeypatch.setattr(settings, "TUS_HOOK_ALLOWED_IPS", "tusd")
    dns["tusd"] = [TUSD_NOW]
    assert (await _hook_from(app_with_db, TUSD_NOW)).status_code == 200
    refused = await _hook_from(app_with_db, STRANGER)
    assert refused.status_code == 403 and refused.json()["code"] == "TUS_HOOK_FORBIDDEN"
    # `docker compose up -d tusd` with a new pin: same name, new address.
    dns["tusd"] = [TUSD_AFTER_RECREATE]
    assert (await _hook_from(app_with_db, TUSD_AFTER_RECREATE)).status_code == 200
    assert (await _hook_from(app_with_db, TUSD_NOW)).status_code == 403


@pytest.mark.asyncio
async def test_a_name_that_does_not_resolve_allows_nothing(app_with_db, monkeypatch, dns):
    monkeypatch.setattr(settings, "TUS_HOOK_ALLOWED_IPS", "tusd")
    resp = await _hook_from(app_with_db, TUSD_NOW)
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [TUSD_NOW, "172.18.0.0/16", f"tusd,{TUSD_NOW}", f"no-such-host, {TUSD_NOW}"])
async def test_addresses_and_ranges_still_work_beside_names(app_with_db, monkeypatch, dns, value):
    monkeypatch.setattr(settings, "TUS_HOOK_ALLOWED_IPS", value)
    assert (await _hook_from(app_with_db, TUSD_NOW)).status_code == 200
    assert (await _hook_from(app_with_db, "10.9.9.9")).status_code == 403


@pytest.mark.asyncio
async def test_unset_still_enforces_nothing(app_with_db, monkeypatch, dns):
    monkeypatch.setattr(settings, "TUS_HOOK_ALLOWED_IPS", "")
    assert (await _hook_from(app_with_db, STRANGER)).status_code == 200


@pytest.mark.asyncio
async def test_the_documented_any_source_value_lets_every_peer_through(app_with_db, monkeypatch, dns):
    """compose now defaults the allowlist to `tusd`, and an empty .env line
    means that default too, so an operator whose tusd sends from elsewhere
    opens it with this value, which docs/configuration.md names."""
    monkeypatch.setattr(settings, "TUS_HOOK_ALLOWED_IPS", "0.0.0.0/0,::/0")
    for peer in (STRANGER, "203.0.113.5", "2001:db8::7"):
        assert (await _hook_from(app_with_db, peer)).status_code == 200, peer
