"""SSRF guards for admin-influenced outbound fetches.

Several endpoints fetch admin-controlled URLs server-side: OIDC discovery /
token / JWKS (issuer URL configured by an admin), the self-update release
check (`updates.api_url`) and outbound webhooks. Without a guard, an admin (or
a compromised admin session) can point these at `http://169.254.169.254/...`
(cloud metadata), `http://127.0.0.1:6379/`, etc. - classic SSRF.

`assert_public_http_url` resolves the host and rejects loopback, link-local
(incl. the 169.254.169.254 metadata range), multicast, reserved and
unspecified addresses **always**. Private LAN ranges (10/8, 172.16/12,
192.168/16, ULA) are rejected unless `allow_private=True` - which the OIDC
path sets, because self-hosting an IdP (Keycloak/Authentik) on the same
private network is a legitimate and common deployment.

`allow_private=True` alone also admits the instance's OWN compose network: in
compose, `redis`, `db`, `tusd`, `clamav` and the backend resolve to private
bridge addresses, not loopback, and the bridge gateway is the docker host.
`refuse_own_networks=True` (the webhook policy) refuses those as well, see
`own_networks`; the other callers do not set it yet.

A NAT64 answer (`64:ff9b::/96`, RFC 6052) is judged by the IPv4 address it
carries, see `_judged_address`: it is what an IPv6-only host's resolver returns
for every IPv4-only name.

This is resolve-then-check: it stops the common static-IP / DNS-to-internal
cases. A determined TOCTOU DNS-rebind between this check and httpx's own
resolution is out of scope (would require pinning the connection to the
validated IP); the realistic admin-SSRF vectors are covered.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import sys
from functools import lru_cache
from urllib.parse import urlparse

from ..middleware.errors import AppError
from .text import split_list

logger = logging.getLogger("fileheron.net")


def assert_safe_host(host: str, port: int, *, allow_private: bool = True) -> None:
    """Same address policy as :func:`assert_public_http_url`, for outbound
    connections that are not URLs.

    The SMTP and IMAP "test connection" endpoints accept an inline host/port
    override, connect synchronously and hand the admin the resulting error
    text - a strictly stronger SSRF primitive than the webhook path, which is
    blind and re-validated per attempt, yet those two had no address check at
    all. `allow_private` defaults True because a mail server on the same LAN is
    an ordinary deployment; loopback, link-local (incl. the cloud-metadata
    address), multicast, reserved and unspecified are refused regardless.
    """
    host = (host or "").strip()
    if not host:
        raise AppError(400, "URL_NOT_ALLOWED", "No host given.")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        # A host that does not resolve cannot be an SSRF target, and these are
        # "test your settings" endpoints whose whole job is to hand back a
        # legible connection error. Raising here would turn every typo into an
        # opaque 400 instead of the "connection failed" hint the admin needs -
        # so let it through and let the SMTP/IMAP layer report it.
        # `assert_public_http_url` deliberately keeps the opposite posture: it
        # validates a URL being STORED, where an unresolvable host is a
        # configuration error worth refusing up front.
        return
    _assert_addresses_allowed(infos, allow_private=allow_private)


# Present in every Docker (`/.dockerenv`) and Podman (`/run/.containerenv`)
# container. Module attributes so a test can point them elsewhere.
_CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")
_ROUTES_V4 = "/proc/net/route"
_ROUTES_V6 = "/proc/net/ipv6_route"

_Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@lru_cache(maxsize=1)
def own_networks() -> tuple[_Network, ...]:
    """The networks this container is attached to, plus its gateways: every
    on-link route in its routing table, and each gateway's address as a /32 or
    /128.

    Under compose that is the instance's own bridge network - every sibling
    service answers there - and its gateway, which is the docker host. Read from
    the kernel's routing table rather than guessed from the container's address
    (health.py's /16), so a webhook to a LAN receiver outside those networks
    still passes. Outside a container (a bare-metal or dev run) the routing table
    is the host's LAN, which stays an allowed target, so this is empty there.
    Read once per process; empty where /proc has no routing table.

    A container on the HOST network sees the host's routing table, so there the
    LAN counts as its own network too. `WEBHOOK_OWN_NETWORK_CIDRS`
    (comma-separated) replaces the derivation for a deployment where it is
    wrong, the same escape `HEALTH_DETAIL_TRUSTED_CIDRS` gives health.py.
    """
    from ..config import settings

    raw = settings.WEBHOOK_OWN_NETWORK_CIDRS.strip()
    if raw:
        configured: list[_Network] = []
        for item in split_list(raw):
            try:
                configured.append(ipaddress.ip_network(item, strict=False))
            except ValueError:
                logger.warning("ignoring unparseable WEBHOOK_OWN_NETWORK_CIDRS entry %r", item)
        return tuple(configured)
    if not any(os.path.exists(p) for p in _CONTAINER_MARKERS):
        return ()
    nets: list[_Network] = []
    for path, parse in ((_ROUTES_V4, _route_v4), (_ROUTES_V6, _route_v6)):
        try:
            with open(path) as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                net = parse(line.split())
            except ValueError, OverflowError:  # the v4 header line, or anything unexpected
                continue
            if net is not None:
                nets.append(net)
    return tuple(dict.fromkeys(nets))


def _route_v4(fields: list[str]) -> _Network | None:
    """One `/proc/net/route` line: Iface Destination Gateway Flags RefCnt Use
    Metric Mask ... - each address the kernel's u32 printed in HOST byte order."""
    if len(fields) < 8 or fields[0] == "lo":
        return None
    dest, gateway, mask = (
        ipaddress.IPv4Address(int(h, 16).to_bytes(4, sys.byteorder)) for h in (fields[1], fields[2], fields[7])
    )
    if int(gateway):
        return ipaddress.ip_network(gateway)
    if int(mask):  # an on-link 0.0.0.0/0 would refuse everything
        return ipaddress.ip_network(f"{dest}/{mask}", strict=False)
    return None


def _route_v6(fields: list[str]) -> _Network | None:
    """One `/proc/net/ipv6_route` line: dest, dest prefix (hex), src, src
    prefix, next hop, metric, refcnt, use, flags, iface - addresses in network
    byte order."""
    if len(fields) < 10 or fields[9] == "lo":
        return None
    hop = ipaddress.IPv6Address(bytes.fromhex(fields[4]))
    if int(hop):
        return ipaddress.ip_network(hop)
    prefix = int(fields[1], 16)
    if prefix:
        return ipaddress.ip_network(f"{ipaddress.IPv6Address(bytes.fromhex(fields[0]))}/{prefix}", strict=False)
    return None


def _in_own_network(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(ip, "ipv4_mapped", None)
    addr = mapped or ip
    return any(addr in net for net in own_networks())


# RFC 6052's well-known prefix. On an IPv6-only host the resolver (DNS64)
# answers for an IPv4-only name with the IPv4 address in the last 32 bits of
# this prefix, and the provider's NAT64 gateway carries the connection there.
# `ipaddress` files the whole of ::/8 as reserved, so judged as it stands every
# such answer was refused: no release check, webhook, SSO discovery or mail
# test for any IPv4-only target, api.github.com among them.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")

_Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def _judged_address(ip: _Address) -> _Address:
    """The address the policy applies to: the IPv4 address a NAT64 answer
    carries, else the address itself. A NAT64 answer for 127.0.0.1 or 10.0.0.5
    is therefore refused or allowed exactly as that IPv4 address would be."""
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _assert_addresses_allowed(infos, *, allow_private: bool, refuse_own_networks: bool = False) -> None:
    for info in infos:
        resolved = ipaddress.ip_address(info[4][0])
        ip = _judged_address(resolved)
        # Always blocked - never a legitimate IdP / release / mail host.
        if (
            ip.is_loopback
            or ip.is_link_local  # incl. 169.254.169.254 cloud-metadata
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise AppError(400, "URL_BLOCKED", f"Host resolves to a non-routable address ({resolved}).")
        # Private LAN ranges: blocked unless explicitly permitted.
        if not allow_private and ip.is_private:
            raise AppError(400, "URL_BLOCKED", f"Host resolves to a private address ({resolved}).")
        if refuse_own_networks and _in_own_network(ip):
            raise AppError(400, "URL_BLOCKED", f"Host resolves to this server's own network ({resolved}).")


def assert_public_http_url(
    url: str,
    *,
    allow_private: bool = False,
    require_https: bool = True,
    refuse_own_networks: bool = False,
) -> None:
    """Raise AppError(400) if `url` is not a safe outbound target."""
    parsed = urlparse(url or "")
    scheme = (parsed.scheme or "").lower()
    if require_https:
        if scheme != "https":
            raise AppError(400, "URL_NOT_ALLOWED", "URL must use https.")
    elif scheme not in ("http", "https"):
        raise AppError(400, "URL_NOT_ALLOWED", "URL must use http or https.")

    host = parsed.hostname
    if not host:
        raise AppError(400, "URL_NOT_ALLOWED", "URL has no host.")

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        # `details.reason` lets a caller tell "may resolve later" from "will
        # never be allowed" without matching the message text.
        raise AppError(400, "URL_BLOCKED", f"Could not resolve host: {host}", details={"reason": "unresolved"}) from e

    _assert_addresses_allowed(infos, allow_private=allow_private, refuse_own_networks=refuse_own_networks)


def ip_in_allowlist(ip: str | None, raw: str | None) -> bool:
    """Whether `ip` matches one entry of a comma-separated list of addresses
    and/or CIDR ranges. Unparseable entries are skipped, an empty list or a
    missing address never matches. The ONE parser for `METRICS_ALLOWED_IPS`
    and `TUS_HOOK_ALLOWED_IPS` - each router carried its own copy of this loop
    (audit 2026-11-07)."""
    if not ip or not (raw or "").strip():
        return False
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for part in split_list(raw):
        try:
            if "/" in part:
                if addr in ipaddress.ip_network(part, strict=False):
                    return True
            elif addr == ipaddress.ip_address(part):
                return True
        except ValueError:
            continue
    return False
