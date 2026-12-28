"""Two Tier 3 findings where the guard could simply be stepped around.

authn-2: the new-device alert bailed out when `ua_fingerprint_hash` returned
falsy, and it returns "" for an absent User-Agent. So an attacker who omitted
the header recorded no known_devices row, fired no alert to the account owner,
and stamped `new_device: False` into the audit row - on every login path, since
they all funnel through finalize_successful_login.

authz-5: GET /api/shares/{id}/public-link was gated on `shares:read`, but it
returns the DECRYPTED plaintext URL and a QR of it - an anonymous, password-free
route to the file bytes. A token issued for metadata reading could therefore
exfiltrate every file its owner had shared, without files:download.
"""

from __future__ import annotations

import pytest

from app.services.api_token import SCOPES
from app.utils.ua_fingerprint import ua_fingerprint_hash


def test_absent_user_agent_still_produces_a_fingerprint():
    """The absence of a UA is itself a fingerprint. The service substitutes a
    sentinel; what matters is that the hash is truthy so the caller's
    `if not ua_hash: return False` bail-out cannot be triggered by omission."""
    assert ua_fingerprint_hash("-")
    # And the empty case that used to reach the bail-out:
    assert ua_fingerprint_hash("") == ""


@pytest.mark.asyncio
async def test_a_sign_in_that_sends_no_user_agent_is_still_a_new_device(db, make_user, client):
    """An absent User-Agent must be fingerprinted, not treated as unknown -
    otherwise omitting the header suppresses the new-device alert. (This
    looked for one line in the service's source; it now signs in without the
    header.)"""
    from app.models.audit_log import AuditEventType, AuditLog
    from app.models.known_device import KnownDevice

    user = make_user(email="quiet@test.local", password="Pass12345678!")
    r = await client.post(
        "/api/auth/login",
        json={"email": "quiet@test.local", "password": "Pass12345678!"},
        headers={"User-Agent": ""},
    )
    assert r.status_code == 200, r.text
    assert db.query(KnownDevice).filter(KnownDevice.user_id == user.id).count() == 1
    row = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.login_success.value).one()
    assert row.extra["new_device"] is True


def test_public_links_read_scope_exists():
    assert "public_links:read" in SCOPES


@pytest.mark.asyncio
async def test_reading_a_public_link_url_needs_its_own_scope(db, make_user, client):
    """shares:read must not be sufficient - that is the escalation. (This
    looked for the scope's name in the route's source; it now asks with each
    token.)"""
    from app.models.share import Share, ShareKind, ShareState
    from app.models.user import UserRole
    from app.services import api_token as api_token_svc

    owner = make_user(email="owner@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.commit()

    async def _asks_with(scopes: list[str]) -> tuple[int, str]:
        _record, token = api_token_svc.create_token(
            db, owner=owner, name=",".join(scopes), scopes=api_token_svc.normalize_scopes(scopes)
        )
        db.commit()
        r = await client.get(f"/api/shares/{share.id}/public-link", headers={"Authorization": f"Bearer {token}"})
        return r.status_code, r.json()["code"]

    assert await _asks_with(["shares:read", "files:download"]) == (403, "INSUFFICIENT_SCOPE")
    # Past the gate: the share simply has no link.
    assert await _asks_with(["public_links:read"]) == (404, "PUBLIC_LINK_NOT_FOUND")


def test_frontend_scope_list_is_in_lockstep():
    """CLAUDE.md requires utils/tokenScopes.ts to mirror the backend SCOPES; a
    scope missing there is un-grantable from the UI."""
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    ts = (repo / "frontend" / "src" / "utils" / "tokenScopes.ts").read_text()
    missing = sorted(s for s in SCOPES if f"'{s}'" not in ts)
    assert not missing, f"scopes absent from the frontend list: {missing}"
