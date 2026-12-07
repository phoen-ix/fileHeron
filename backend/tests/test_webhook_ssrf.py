"""M2/M9: webhook URLs are SSRF-guarded at create AND at delivery time."""

from __future__ import annotations

import pytest

from app.models.user import UserRole


@pytest.fixture
def admin_headers(make_user, login_as):
    async def _go():
        make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
        token, _ = await login_as("admin@test.local", "Pass12345678!")
        return {"Authorization": f"Bearer {token}"}

    return _go


@pytest.mark.asyncio
async def test_create_blocks_ssrf_url(client, admin_headers):
    headers = await admin_headers()
    for bad in ("http://127.0.0.1:6379/", "https://169.254.169.254/latest/meta-data/"):
        r = await client.post(
            "/api/admin/webhooks",
            json={"name": "x", "url": bad, "event_types": ["share_created"]},
            headers=headers,
        )
        assert r.status_code == 400, r.text
        assert r.json()["code"] in ("URL_BLOCKED", "URL_NOT_ALLOWED")


@pytest.mark.asyncio
async def test_delivery_blocks_ssrf_url(db, make_user, monkeypatch):
    """A webhook row pointing at an internal target (e.g. one slipped in via a
    config-backup import) is blocked at delivery and never POSTed."""
    from app.models.webhook import Webhook, WebhookDelivery, WebhookDeliveryStatus
    from app.utils.crypto import encrypt_setting
    from app.workers import webhook_deliver as wd_mod
    from app.workers.webhook_deliver import webhook_deliver

    admin = make_user(email="a@test.local", role=UserRole.admin)
    wh = Webhook(
        name="evil",
        url="http://127.0.0.1:6379/",
        secret_encrypted=encrypt_setting("s"),
        event_types=["*"],
        active=True,
        created_by_id=admin.id,
    )
    db.add(wh)
    db.commit()

    monkeypatch.setattr(wd_mod, "SessionLocal", lambda: db)
    result = await webhook_deliver(None, wh.id, "webhook.ping", {"metadata": {}})

    # Blocked terminally (not "retry", which is what a real refused POST would give).
    assert result["status"] == "blocked"
    db.expire_all()
    d = db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == wh.id).one()
    assert d.status == WebhookDeliveryStatus.failed
    assert "blocked" in (d.error or "")


# --- the instance's own compose network --------------------------------------
#
# A routing table as a container on the compose bridge sees it: default via
# the bridge gateway (the docker host), the bridge /16 on-link, and an IPv6
# bridge network with its gateway. The host LAN (192.168.1.0/24) is NOT here.
_ROUTE_V4 = """Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT
eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0
eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0
lo\t0000007F\t00000000\t0001\t0\t0\t0\t000000FF\t0\t0\t0
"""
_ROUTE_V6 = (
    "fd00dead000000000000000000000000 40 00000000000000000000000000000000 00 "
    "00000000000000000000000000000000 00000100 00000001 00000000 00000001     eth0\n"
    "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
    "fd00dead000000000000000000000001 00000400 00000001 00000000 00000003     eth0\n"
    "00000000000000000000000000000001 80 00000000000000000000000000000000 00 "
    "00000000000000000000000000000000 00000000 00000001 00000000 80200001       lo\n"
)


@pytest.fixture
def compose_container(tmp_path, monkeypatch):
    """Point `own_networks` at a fake container and routing table."""
    from app.utils import net

    (tmp_path / "dockerenv").write_text("")
    (tmp_path / "route").write_text(_ROUTE_V4)
    (tmp_path / "ipv6_route").write_text(_ROUTE_V6)
    monkeypatch.setattr(net, "_CONTAINER_MARKERS", (str(tmp_path / "dockerenv"),))
    monkeypatch.setattr(net, "_ROUTES_V4", str(tmp_path / "route"))
    monkeypatch.setattr(net, "_ROUTES_V6", str(tmp_path / "ipv6_route"))
    monkeypatch.setattr("app.config.settings.WEBHOOK_OWN_NETWORK_CIDRS", "")
    net.own_networks.cache_clear()
    yield tmp_path
    net.own_networks.cache_clear()


def _resolves_to(monkeypatch, address: str) -> None:
    import socket

    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    monkeypatch.setattr(
        "app.utils.net.socket.getaddrinfo",
        lambda host, port, *a, **kw: [(family, socket.SOCK_STREAM, 6, "", (address, port or 80))],
    )


def test_own_networks_are_read_from_the_routing_table(compose_container):
    """What the kernel routes on-link, plus each gateway - and nothing on `lo`,
    nothing for the host's LAN."""
    import ipaddress

    from app.utils import net

    assert set(net.own_networks()) == {
        ipaddress.ip_network("172.18.0.1/32"),
        ipaddress.ip_network("172.18.0.0/16"),
        ipaddress.ip_network("fd00:dead::/64"),
        ipaddress.ip_network("fd00:dead::1/128"),
    }


def test_outside_a_container_nothing_extra_is_refused(compose_container):
    """A bare-metal or dev run's routing table is the host's own LAN, which is
    exactly where a self-hosted receiver lives."""
    from app.utils import net

    (compose_container / "dockerenv").unlink()
    net.own_networks.cache_clear()
    assert net.own_networks() == ()


def test_the_operator_can_name_the_own_networks_instead(compose_container, monkeypatch):
    """For a deployment the derivation gets wrong - a container on the host
    network sees the host's LAN as its own - the operator names the networks.
    Set, it REPLACES the routing table; junk entries are dropped."""
    import ipaddress

    from app.utils import net

    monkeypatch.setattr("app.config.settings.WEBHOOK_OWN_NETWORK_CIDRS", "172.30.0.0/16, not-a-cidr")
    net.own_networks.cache_clear()
    assert net.own_networks() == (ipaddress.ip_network("172.30.0.0/16"),)


def test_no_routing_table_is_no_refusal_and_no_crash(compose_container):
    from app.utils import net

    (compose_container / "route").unlink()
    (compose_container / "ipv6_route").write_text("garbage\n")
    net.own_networks.cache_clear()
    assert net.own_networks() == ()


@pytest.mark.parametrize(
    "address",
    ["172.18.0.5", "172.18.0.1", "::ffff:172.18.0.7", "fd00:dead::25"],
    ids=["compose-service", "bridge-gateway", "mapped-v4", "v6-bridge"],
)
@pytest.mark.asyncio
async def test_a_webhook_into_the_own_network_is_refused_at_create_and_update(
    client, admin_headers, monkeypatch, compose_container, address
):
    """`http://tusd:8080/` or the bridge gateway passed `allow_private=True`,
    and Test plus the delivery log (status / refused / timeout) mapped the
    compose services and the docker host for a compromised admin session."""
    headers = await admin_headers()
    _resolves_to(monkeypatch, "192.168.1.20")
    made = await client.post(
        "/api/admin/webhooks",
        json={"name": "lan", "url": "http://receiver.lan/hook", "event_types": ["share_created"]},
        headers=headers,
    )
    assert made.status_code == 201, "a LAN receiver outside the own network must stay allowed"

    _resolves_to(monkeypatch, address)
    created = await client.post(
        "/api/admin/webhooks",
        json={"name": "x", "url": "http://tusd:8080/", "event_types": ["share_created"]},
        headers=headers,
    )
    updated = await client.patch(
        f"/api/admin/webhooks/{made.json()['id']}", json={"url": "http://tusd:8080/"}, headers=headers
    )
    for resp in (created, updated):
        assert resp.status_code == 400, resp.text
        assert resp.json()["code"] == "URL_BLOCKED"


@pytest.mark.asyncio
async def test_a_delivery_into_the_own_network_is_blocked(db, make_user, monkeypatch, compose_container):
    """A row that reached the table past the create check (a config-backup
    import) is refused on every attempt, terminally, and never POSTed."""
    from app.models.webhook import Webhook, WebhookDelivery, WebhookDeliveryStatus
    from app.utils.crypto import encrypt_setting
    from app.workers import webhook_deliver as wd_mod

    admin = make_user(email="a@test.local", role=UserRole.admin)
    wh = Webhook(
        name="imported",
        url="http://redis:6379/",
        secret_encrypted=encrypt_setting("s"),
        event_types=["*"],
        active=True,
        created_by_id=admin.id,
    )
    db.add(wh)
    db.commit()
    _resolves_to(monkeypatch, "172.18.0.3")

    def _no_post(*_a, **_kw):
        raise AssertionError("an own-network target was POSTed")

    monkeypatch.setattr(wd_mod.httpx, "AsyncClient", _no_post)
    result = await wd_mod.webhook_deliver(None, wh.id, "webhook.ping", {"metadata": {}})

    assert result["status"] == "blocked"
    d = db.query(WebhookDelivery).filter(WebhookDelivery.webhook_id == wh.id).one()
    assert d.status == WebhookDeliveryStatus.failed
    assert "own network" in (d.error or "")
