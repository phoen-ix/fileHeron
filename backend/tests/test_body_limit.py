"""Request bodies are capped in the process, per route, before FastAPI buffers them.

FastAPI reads and parses a body before authentication or any handler code, and
the only cap was nginx's 64k on /api/telemetry/ - which the documented Traefik
routing of /api never passes. Two concurrent 400 MB posts to the anonymous 404
beacon, or to /api/auth/login, would OOM-kill the backend (audit 2026-12-06,
B5-01).
"""

from __future__ import annotations

import pytest
from fastapi import params

from app import main
from app.main import app
from app.middleware.body_limit import BodyLimitMiddleware
from app.models.user import UserRole
from app.routers.admin.backup import _MAX_IMPORT_BYTES
from app.routers.admin.settings.branding import _LOGO_MAX_BYTES
from app.services import settings_registry

from ._route_helpers import iter_effective_routes

_KIB = 1024
_MIB = 1024 * 1024


class _Body:
    """A request body handed over in chunks, counting what the app pulled."""

    def __init__(self, total: int, chunk: int = 64 * _KIB):
        self.total = total
        self.chunk = chunk
        self.pulled = 0

    async def __aiter__(self):
        while self.pulled < self.total:
            n = min(self.chunk, self.total - self.pulled)
            self.pulled += n
            yield b" " * n


def _installed() -> BodyLimitMiddleware:
    entry = next(m for m in app.user_middleware if m.cls is BodyLimitMiddleware)
    return BodyLimitMiddleware(None, **entry.kwargs)


def _assert_refused(resp):
    assert resp.status_code == 413, resp.text
    body = resp.json()
    assert body["code"] == "PAYLOAD_TOO_LARGE"
    # The envelope every error carries, and the headers of the layers outside.
    assert body["request_id"] == resp.headers["x-request-id"]
    assert resp.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_a_declared_length_over_the_cap_is_refused_before_a_byte_is_read(client):
    body = _Body(5 * _MIB)

    resp = await client.post(
        "/api/telemetry/page-404",
        content=body,
        headers={"content-type": "application/json", "content-length": str(body.total)},
    )

    _assert_refused(resp)
    assert body.pulled == 0


@pytest.mark.asyncio
async def test_a_chunked_body_is_cut_off_at_the_cap(client):
    """No Content-Length to check up front: the read that crosses the cap
    stops it, so the process never holds more than about the cap."""
    body = _Body(8 * _MIB)

    resp = await client.post("/api/auth/login", content=body, headers={"content-type": "application/json"})

    _assert_refused(resp)
    assert body.pulled <= main.BODY_LIMIT_DEFAULT + body.chunk


@pytest.mark.asyncio
async def test_the_cap_follows_the_route(client):
    """80 KiB is over the beacons' 64 KiB but well under the JSON default: the
    login route reads it (and answers about its content, not its size)."""
    padding = "x" * (80 * _KIB)
    beacon = await client.post("/api/telemetry/page-404", json={"path": "/x", "pad": padding})
    login = await client.post("/api/auth/login", json={"email": "a@test.local", "password": "p", "pad": padding})

    _assert_refused(beacon)
    assert login.status_code != 413, login.text


@pytest.mark.asyncio
async def test_a_small_beacon_still_goes_through(client):
    resp = await client.post("/api/telemetry/page-404", json={"path": "/x"})

    assert resp.status_code == 204, resp.text


def _upload_routes() -> dict[str, set[str]]:
    routes: dict[str, set[str]] = {}
    for path, methods, dependant in iter_effective_routes(app):
        if any(isinstance(f.field_info, params.File) for f in dependant.body_params):
            routes.setdefault(path, set()).update(methods)
    return routes


def test_every_upload_route_has_its_own_cap():
    """The JSON default would refuse every real upload. A new route taking a
    file must be given its cap here, deliberately."""
    limiter = _installed()
    routes = _upload_routes()

    assert len(routes) >= 4, routes  # the walk saw the app
    assert {path: limiter.cap_for(path) > main.BODY_LIMIT_DEFAULT for path in routes} == dict.fromkeys(routes, True)


@pytest.mark.parametrize(
    ("path", "own_limit"),
    [
        (
            "/api/uploads/direct",
            settings_registry.BY_KEY[settings_registry.K.MAX_DIRECT_UPLOAD_BYTES].max,
        ),
        ("/api/admin/backup/import", _MAX_IMPORT_BYTES),
        ("/api/admin/backup/import/preview", _MAX_IMPORT_BYTES),
        ("/api/admin/settings/branding/logo", _LOGO_MAX_BYTES),
    ],
)
def test_an_upload_route_keeps_room_above_its_own_limit(path, own_limit):
    """So a file just over the route's own limit still gets the route's own
    answer (BACKUP_TOO_LARGE, LOGO_TOO_LARGE, DIRECT_UPLOAD_TOO_LARGE) and no
    file it accepts is cut off by its multipart framing."""
    assert _installed().cap_for(path) >= own_limit + 64 * _KIB


def test_json_routes_get_the_default_and_the_beacons_less():
    limiter = _installed()

    assert limiter.cap_for("/api/auth/login") == main.BODY_LIMIT_DEFAULT
    assert limiter.cap_for("/api/admin/settings/legal") == main.BODY_LIMIT_DEFAULT
    assert limiter.cap_for("/api/telemetry/csp-report") == 64 * _KIB
    # The legal pages are the largest JSON body: four 50,000-character texts,
    # even if every character took four bytes.
    assert main.BODY_LIMIT_DEFAULT > 4 * 50_000 * 4


@pytest.mark.asyncio
async def test_a_logo_over_the_json_default_still_uploads(make_user, client, login_as):
    make_user(email="logo@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("logo@test.local", "Pass12345678!")
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * (_MIB + 512 * _KIB)

    resp = await client.post(
        "/api/admin/settings/branding/logo",
        files={"file": ("logo.png", png, "image/png")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 201, resp.text
