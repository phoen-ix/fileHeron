"""Both SSE streams authenticate through ONE resolver.

The two live streams sit outside the global `_gate` (EventSource cannot send an
Authorization header) and each resolved its caller by hand. The 2026-07-30 fix
that made the bearer path enforce mandatory-2FA enrolment landed in the
notifications stream only, so an admin who had not enrolled - refused by every
gated admin route - could still read the admin channel through
`/api/admin/system/stream` with a Bearer JWT (audit 2026-12-06, B4-12).
"""

from __future__ import annotations

import pytest

from app.models.user import UserRole
from app.services import settings as settings_svc
from app.services import sse as sse_svc

PW = "Pass12345678!"
STREAMS = ["/api/admin/system/stream", "/api/notifications/stream"]


@pytest.fixture
def one_frame_streams(monkeypatch):
    """The stream bodies themselves need Redis; the question here is only who
    gets to open one."""

    async def _one_frame(*_args, **_kwargs):
        yield b": opened\n\n"

    monkeypatch.setattr(sse_svc, "stream_admin_events", _one_frame)
    monkeypatch.setattr(sse_svc, "stream_for_user", _one_frame)
    for name in ("try_acquire_admin_stream", "try_acquire_user_stream"):
        monkeypatch.setattr(sse_svc, name, lambda _uid: True)
    for name in ("release_admin_stream", "release_user_stream"):
        monkeypatch.setattr(sse_svc, name, lambda _uid: None)


async def _bearer(make_user, login_as, role=UserRole.admin):
    make_user(email="streamer@test.local", role=role, password=PW)
    token, _ = await login_as("streamer@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


def _require_2fa_for_admins(db):
    settings_svc.set_value(db, key=settings_svc.Keys.TWOFA_REQUIRED_ROLES, value='["admin"]', actor=None)
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", STREAMS)
async def test_a_bearer_stream_refuses_an_admin_who_has_not_enrolled(
    db, make_user, login_as, client, one_frame_streams, path
):
    headers = await _bearer(make_user, login_as)
    _require_2fa_for_admins(db)

    resp = await client.get(path, headers=headers)

    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "TWOFA_SETUP_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", STREAMS)
async def test_a_bearer_stream_opens_without_the_policy(db, make_user, login_as, client, one_frame_streams, path):
    """Control: the same request streams once the policy does not cover it."""
    headers = await _bearer(make_user, login_as)

    resp = await client.get(path, headers=headers)

    assert resp.status_code == 200, resp.text
    assert resp.text == ": opened\n\n"


@pytest.mark.asyncio
async def test_the_admin_stream_still_refuses_a_non_admin(db, make_user, login_as, client, one_frame_streams):
    headers = await _bearer(make_user, login_as, role=UserRole.employee)

    resp = await client.get("/api/admin/system/stream", headers=headers)

    assert resp.status_code == 403, resp.text
    assert resp.json()["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_the_admin_stream_refuses_a_token_for_a_disabled_account(db, make_user, client, one_frame_streams):
    """The token path now answers like the notifications stream does."""
    from app.services import sse_token

    admin = make_user(email="gone@test.local", role=UserRole.admin, is_disabled=True)

    resp = await client.get(f"/api/admin/system/stream?token={sse_token.issue(admin.id)}")

    assert resp.status_code == 401, resp.text
    assert resp.json()["code"] == "INVALID_SSE_TOKEN"
