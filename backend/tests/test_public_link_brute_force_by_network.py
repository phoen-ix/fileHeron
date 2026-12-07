"""A public link's password throttle counts an IPv6 caller by its /64.

The per-source 429 and the link-wide lock's "failures from at least three
distinct IPs" both compared exact addresses. One /64 rotating addresses - a VPS
customer holds 2^64 of them - therefore never met the per-source cap, and on its
own supplied the three distinct addresses that lock the link for every recipient:
the single-source denial of service audit M5 closed for IPv4. Both now count
`client_ip.source_of`, the unit the Redis limiters count (audit 2026-12-06).
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.models.public_link import PublicLink
from app.models.share import Share, ShareKind, ShareState
from app.models.user import UserRole
from app.services import public_link as public_link_svc

PASSWORD = "correct horse battery staple"
_NET = "2a01:4f8:c17:1a2b"


@pytest.fixture
def link(db, make_user, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_LINK_PASSWORD_RATE_LIMIT", 3)
    monkeypatch.setattr(settings, "PUBLIC_LINK_PASSWORD_WINDOW_SEC", 900)
    owner = make_user(email="owner@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.commit()
    created = public_link_svc.create_link(
        db, actor=owner, share=share, password=PASSWORD, download_limit=None, notify_on_download=False
    )
    db.commit()
    return created


async def _unlock_from(app, token: str, ip: str, password: str = "wrong"):
    async with AsyncClient(transport=ASGITransport(app=app, client=(ip, 40000)), base_url="http://test") as ac:
        return await ac.post(f"/api/public/{token}/unlock", json={"password": password})


def _locked(db, created) -> bool:
    db.expire_all()
    return db.get(PublicLink, created.record.id).locked_until is not None


@pytest.mark.asyncio
async def test_one_64_rotating_addresses_is_one_source(app_with_db, db, link):
    token = link.plaintext_token

    codes = [(await _unlock_from(app_with_db, token, f"{_NET}::{i:x}")).json()["code"] for i in range(1, 5)]

    assert codes == ["INVALID_PUBLIC_PASSWORD"] * 3 + ["PUBLIC_LINK_RATE_LIMITED"], codes
    assert not _locked(db, link), "one /64 locked the link for every recipient"
    recipient = await _unlock_from(app_with_db, token, "198.51.100.20", PASSWORD)
    assert recipient.status_code == 200, recipient.text


@pytest.mark.asyncio
async def test_three_networks_still_lock_the_link(app_with_db, db, link):
    """Control: the distributed signal is still live - three /64s are three sources."""
    token = link.plaintext_token

    for net in ("2a01:4f8:c17:1a2b", "2a01:4f8:c17:1a2c", "2a01:4f8:c17:1a2d"):
        assert (await _unlock_from(app_with_db, token, f"{net}::1")).status_code == 401

    assert _locked(db, link)
