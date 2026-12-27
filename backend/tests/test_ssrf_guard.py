"""Regression: assert_public_http_url blocks SSRF targets (finding M3)."""

from __future__ import annotations

import socket

import pytest

from app.middleware.errors import AppError
from app.utils.net import assert_public_http_url, assert_safe_host


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:6379/",  # loopback / internal redis
        "http://localhost/",  # loopback by name
        "https://169.254.169.254/latest/",  # cloud metadata (link-local)
        "http://[::1]:8000/",  # IPv6 loopback
        "http://0.0.0.0/",  # unspecified
    ],
)
def test_blocks_non_routable(url):
    with pytest.raises(AppError) as exc:
        assert_public_http_url(url, allow_private=True, require_https=False)
    assert exc.value.status_code == 400


def test_blocks_private_when_not_allowed():
    with pytest.raises(AppError):
        assert_public_http_url("http://10.0.0.5/", allow_private=False, require_https=False)
    with pytest.raises(AppError):
        assert_public_http_url("http://192.168.1.10/", allow_private=False, require_https=False)


def test_allows_private_when_permitted():
    # Self-hosted IdP on a LAN - must be allowed under allow_private=True.
    assert_public_http_url("http://10.0.0.5/realms/fh", allow_private=True, require_https=False)
    assert_public_http_url("http://192.168.1.10:8080/", allow_private=True, require_https=False)


def test_requires_https_when_demanded():
    with pytest.raises(AppError):
        assert_public_http_url("http://example.com/", allow_private=False, require_https=True)


def _resolves_to(monkeypatch, *addresses):
    def _fake(_host, port, *_a, **_k):
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (a, port))
            for a in addresses
        ]

    monkeypatch.setattr("app.utils.net.socket.getaddrinfo", _fake)


def test_allows_public_https(monkeypatch):
    # A public, routable https host. The address is given, not looked up: the
    # test is about the verdict, and a live lookup made it depend on the
    # resolver of whatever machine ran it.
    _resolves_to(monkeypatch, "140.82.121.5")
    assert_public_http_url("https://api.github.com/repos/x/y/releases", allow_private=False)


def test_a_name_is_never_looked_up_on_the_network_in_this_suite():
    """conftest's `_fixed_name_lookup` answers for every name. If this fails the
    guard has grown a lookup that fixture does not cover."""
    from app.utils import net
    from tests.conftest import FIXED_PUBLIC_ADDRESS

    infos = net.socket.getaddrinfo("no-such-host.example.org", 443, proto=socket.IPPROTO_TCP)
    assert [i[4][0] for i in infos] == [FIXED_PUBLIC_ADDRESS]
    assert_public_http_url("https://no-such-host.example.org/", allow_private=False)
    with pytest.raises(AppError) as exc:
        assert_public_http_url("https://gone.invalid/", allow_private=False)
    assert exc.value.details == {"reason": "unresolved"}


# An IPv6-only host reaches an IPv4-only name through DNS64/NAT64: its resolver
# answers with the IPv4 address inside 64:ff9b::/96 (RFC 6052). `ipaddress`
# calls that whole range reserved, so the guard refused every such answer.


def test_a_nat64_answer_for_a_public_address_is_allowed(monkeypatch):
    _resolves_to(monkeypatch, "64:ff9b::8c52:7905")  # 140.82.121.5
    assert_public_http_url("https://api.github.com/repos/x/y/releases", allow_private=False)
    assert_safe_host("smtp.example.org", 587)


@pytest.mark.parametrize(
    ("address", "carries"),
    [
        ("64:ff9b::7f00:1", "127.0.0.1"),
        ("64:ff9b::a9fe:a9fe", "169.254.169.254"),
        ("64:ff9b::", "0.0.0.0"),
        ("64:ff9b::e000:1", "224.0.0.1"),
    ],
)
def test_a_nat64_answer_is_judged_by_the_address_it_carries(monkeypatch, address, carries):
    _resolves_to(monkeypatch, address)
    with pytest.raises(AppError) as exc:
        assert_public_http_url("https://x.example.org/", allow_private=True)
    assert exc.value.code == "URL_BLOCKED"
    assert address in exc.value.message, carries


def test_a_nat64_answer_for_a_private_address_follows_allow_private(monkeypatch):
    _resolves_to(monkeypatch, "64:ff9b::a00:5")  # 10.0.0.5
    assert_public_http_url("https://idp.example.org/", allow_private=True)
    with pytest.raises(AppError) as exc:
        assert_public_http_url("https://idp.example.org/", allow_private=False)
    assert "private address (64:ff9b::a00:5)" in exc.value.message


def test_only_the_well_known_prefix_is_read_as_nat64(monkeypatch):
    # One bit outside the /96: still the reserved range, and still refused.
    _resolves_to(monkeypatch, "64:ff9b:0:0:0:1:8c52:7905")
    with pytest.raises(AppError):
        assert_public_http_url("https://x.example.org/", allow_private=True)


def test_one_refused_answer_among_several_refuses_the_host(monkeypatch):
    _resolves_to(monkeypatch, "140.82.121.5", "64:ff9b::7f00:1")
    with pytest.raises(AppError):
        assert_public_http_url("https://x.example.org/", allow_private=True)


def test_the_refusal_names_the_address(monkeypatch):
    _resolves_to(monkeypatch, "127.0.0.1")
    with pytest.raises(AppError) as exc:
        assert_public_http_url("https://x.example.org/", allow_private=True)
    assert exc.value.message == "Host resolves to a non-routable address (127.0.0.1)."
