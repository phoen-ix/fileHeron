"""Tamper-proof OIDC connect-state cookie (Batch 3). The connect callback is a
top-level IdP browser redirect with no Bearer, so it trusts the user_id inside the
HMAC-signed state cookie - a forged one must be rejected."""

from __future__ import annotations

from app.routers.oidc_connect import _CONNECT_DOMAIN, _pack, _unpack
from app.utils import signed_token

_NOTHING = (None, None, None, None, None)


def test_connect_state_cookie_roundtrips_and_rejects_tampering():
    packed = _pack("st4te", "prov-1", 42, "n0nce", 1_765_000_000)
    assert _unpack(packed) == ("st4te", "prov-1", 42, "n0nce", 1_765_000_000)

    # Flip the embedded user_id -> the HMAC no longer matches -> rejected.
    forged = packed.replace("::42::", "::99::")
    assert _unpack(forged) == _NOTHING
    # The issue time is what the revocation check reads, so it is signed too.
    assert _unpack(packed.replace("::1765000000.", "::1765099999.")) == _NOTHING
    # Unsigned / truncated / empty values are rejected too.
    assert _unpack("st4te::prov-1::42::n0nce::1765000000") == _NOTHING
    assert _unpack(None) == _NOTHING


def test_a_cookie_without_an_issue_time_fails_closed():
    """The four-part cookie a browser may still hold across the update."""
    payload = "st4te::prov-1::42::n0nce"
    older = f"{payload}.{signed_token.sign(payload.encode('utf-8'), domain=_CONNECT_DOMAIN)}"
    assert _unpack(older) == _NOTHING
