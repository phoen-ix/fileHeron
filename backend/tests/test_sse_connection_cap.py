"""Regression: per-user SSE connection cap (finding M4)."""

from __future__ import annotations

import pytest

from app.middleware.errors import AppError
from app.models.user import UserRole
from app.routers import notifications as notifications_router
from app.routers.admin import system as system_router
from app.services import sse as sse_svc
from app.services import sse_token as sse_token_svc


def test_acquire_release_caps_per_user():
    uid = 4242
    # Reset any residue.
    sse_svc._active_streams.pop(uid, None)

    # Acquire up to the cap.
    for _ in range(sse_svc.MAX_STREAMS_PER_USER):
        assert sse_svc.try_acquire_user_stream(uid) is True
    # One past the cap is refused.
    assert sse_svc.try_acquire_user_stream(uid) is False

    # Releasing one frees a slot.
    sse_svc.release_user_stream(uid)
    assert sse_svc.try_acquire_user_stream(uid) is True

    # Drain back to zero - the key is removed (no unbounded dict growth).
    for _ in range(sse_svc.MAX_STREAMS_PER_USER):
        sse_svc.release_user_stream(uid)
    assert uid not in sse_svc._active_streams
    # Over-release is harmless.
    sse_svc.release_user_stream(uid)
    assert uid not in sse_svc._active_streams


def test_cap_is_per_user():
    a, b = 111, 222
    sse_svc._active_streams.pop(a, None)
    sse_svc._active_streams.pop(b, None)
    for _ in range(sse_svc.MAX_STREAMS_PER_USER):
        assert sse_svc.try_acquire_user_stream(a) is True
    # User A is full but user B is unaffected.
    assert sse_svc.try_acquire_user_stream(a) is False
    assert sse_svc.try_acquire_user_stream(b) is True
    # cleanup
    for _ in range(sse_svc.MAX_STREAMS_PER_USER + 1):
        sse_svc.release_user_stream(a)
        sse_svc.release_user_stream(b)


# --- a stream the client left before it began -------------------------------


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Caller:
    id = 9191
    role = UserRole.admin


class _Request:
    headers: dict[str, str] = {}


class _Db:
    def close(self) -> None:
        pass


def _open_bell():
    return notifications_router.stream(request=_Request(), db=_Db(), token="t", last_event_id=None, authorization=None)


def _open_admin():
    return system_router.system_stream(request=_Request(), db=_Db(), token="t", authorization=None)


_ROUTES = {
    "bell": (_open_bell, sse_svc._active_streams),
    "admin": (_open_admin, sse_svc._active_admin_streams),
}


@pytest.fixture
def clock(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(sse_svc, "monotonic", clock)
    monkeypatch.setattr(sse_token_svc, "resolve_stream_user", lambda *_a, **_k: _Caller())
    yield clock
    for _open, counter in _ROUTES.values():
        counter.pop(_Caller.id, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(_ROUTES))
async def test_a_stream_whose_body_never_started_frees_its_slot(route, clock):
    """The route takes the slot before it answers and frees it in the body's
    `finally`. A body Starlette never starts - the tab closed or reloaded
    between auth and the response start - never runs that `finally`, and five
    such streams left the user's bell or admin page answering 429 until the
    process restarted."""
    open_stream, counter = _ROUTES[route]
    counter.pop(_Caller.id, None)
    for _ in range(sse_svc.MAX_STREAMS_PER_USER):
        await open_stream()  # dropped unstarted, as a client that left leaves it

    with pytest.raises(AppError) as refused:
        await open_stream()
    assert refused.value.status_code == 429, "control: within a stream's lifetime the slots still count"

    clock.now += sse_svc._SLOT_LIFETIME_SEC
    response = await open_stream()
    assert response.media_type == "text/event-stream"


def test_a_slot_outlives_its_stream():
    """The lifetime is a backstop for a leak, never shorter than a stream."""
    assert sse_svc._SLOT_LIFETIME_SEC > sse_svc.CONNECTION_TTL_SEC
