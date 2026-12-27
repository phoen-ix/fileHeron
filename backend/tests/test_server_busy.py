"""What happens ABOVE the limit (promotion analysis F-028).

At 100 concurrent downloads the app answered nobody for minutes, its own health
check included, with an idle processor: every request held a database connection
and waited for a second one. Removing that second connection is pinned in
`test_deferred_webhook_emit.py`. This file pins the three things that keep a
full pool from looking like a dead server:

- a request that finds no free connection is answered quickly and retryably
  (`503 SERVER_BUSY`), not with a 500 after half a minute;
- the health check asks the database on a connection of its own, so a busy pool
  is not reported as a database outage (and the container as unhealthy);
- fewer handlers run at once than the pool has connections.
"""

from __future__ import annotations

import anyio.to_thread
import pytest
from sqlalchemy.exc import TimeoutError as SAPoolTimeout

from app import database, main
from app.config import settings
from app.middleware import errors as errors_mod
from app.routers import health as health_mod


@pytest.fixture(autouse=True)
def _fresh_probe(monkeypatch):
    monkeypatch.setattr(health_mod, "_db_probe", None)


@pytest.mark.asyncio
async def test_a_request_that_finds_no_free_connection_is_told_busy_and_to_retry(client, monkeypatch):
    captured: list = []
    monkeypatch.setattr(errors_mod, "_maybe_enqueue_error_event", lambda *a, **kw: captured.append(kw))

    def no_connection(_db):
        raise SAPoolTimeout("QueuePool limit of size 10 overflow 20 reached, connection timed out, timeout 5.00")

    monkeypatch.setattr(health_mod.oidc_admin_svc, "list_enabled_providers", no_connection)

    r = await client.get("/api/config-public")

    assert r.status_code == 503
    body = r.json()
    assert body["code"] == "SERVER_BUSY"
    assert body["request_id"] == r.headers["x-request-id"]
    assert r.headers["retry-after"] == "2"
    # Served inside the middleware stack, unlike a 500: the usual headers are there.
    assert "x-content-type-options" in r.headers
    # Not captured: writing an error-log row needs a connection too, and under
    # overload that doubled every request's wait.
    assert captured == []


def test_the_wait_for_a_connection_is_short():
    assert settings.DB_POOL_TIMEOUT_SEC <= 10


@pytest.mark.asyncio
async def test_the_health_check_asks_the_database_outside_the_pool_and_remembers_the_answer(client, monkeypatch):
    asked: list[int] = []

    def probe() -> float:
        asked.append(1)
        return 1.5

    monkeypatch.setattr(database, "probe_latency_ms", probe)
    # The pool is of no use to anyone: the health check must not go near it.
    monkeypatch.setattr(database, "SessionLocal", lambda: pytest.fail("the health check took a pooled connection"))

    for _ in range(3):
        r = await client.get("/api/health")
        assert (r.status_code, r.json()["status"]) == (200, "ok")
    assert len(asked) == 1, "an anonymous route must not open a database connection per call"


@pytest.mark.asyncio
async def test_a_database_that_does_not_answer_is_still_a_503(client, monkeypatch):
    def down() -> float:
        raise OSError("connection refused")

    monkeypatch.setattr(database, "probe_latency_ms", down)

    r = await client.get("/api/health")

    assert (r.status_code, r.json()["status"]) == (503, "db_unavailable")


def test_the_probe_answers_on_the_suites_database():
    assert database.probe_latency_ms() >= 0


@pytest.mark.asyncio
async def test_fewer_handlers_run_at_once_than_the_pool_has_connections(monkeypatch):
    """Starlette's own limit is 40 threads, above the pool's 30 connections: with
    every handler holding one connection, a handler that needs a second for a
    moment waits for a pool that cannot give it. Start-up sets the limit."""
    connections = settings.DB_POOL_SIZE + settings.DB_POOL_MAX_OVERFLOW
    assert 0 < database.request_thread_limit() < connections

    limiter = anyio.to_thread.current_default_thread_limiter()
    before = limiter.total_tokens
    monkeypatch.setattr(main, "bootstrap_admin_if_configured", lambda _db: None)
    try:
        async with main.lifespan(main.app):
            assert limiter.total_tokens == database.request_thread_limit()
    finally:
        limiter.total_tokens = before


# ---------------------------------------------------------------------------
# The door: only as many inside as can be served at once
# ---------------------------------------------------------------------------
#
# Removing the second connection per request was not enough. Re-measured with
# it gone (2026-12-27): 25 visitors, 26 downloads a second; 100 visitors, ONE a
# second, most of the rest refused. A request kept its connection while it
# queued for a thread, and a handler kept its thread while it waited for a
# connection. The wait now happens at the door, where a waiting request holds
# nothing.


class _Inside:
    """An ASGI app whose requests stay inside until the test lets them answer."""

    def __init__(self) -> None:
        import asyncio

        self.entered: list[str] = []
        self.may_answer: dict[str, asyncio.Event] = {}
        self.may_finish: dict[str, asyncio.Event] = {}

    async def __call__(self, scope, receive, send) -> None:
        import asyncio

        path = scope["path"]
        self.entered.append(path)
        await self.may_answer.setdefault(path, asyncio.Event()).wait()
        if path.endswith("/boom"):
            raise RuntimeError("handler failed")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await self.may_finish.setdefault(path, asyncio.Event()).wait()
        await send({"type": "http.response.body", "body": b"ok"})

    def answer(self, path: str) -> None:
        import asyncio

        self.may_answer.setdefault(path, asyncio.Event()).set()

    def finish(self, path: str) -> None:
        import asyncio

        self.may_finish.setdefault(path, asyncio.Event()).set()


async def _call(door, path: str, sent: list | None = None):
    out = sent if sent is not None else []

    async def send(message):
        out.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    await door({"type": "http", "path": path, "state": {"request_id": "rid-1"}}, receive, send)
    return out


async def _settle() -> None:
    import asyncio

    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_only_as_many_are_inside_as_the_limit_and_the_next_enters_when_a_response_starts():
    import asyncio

    from app.middleware.admission import AdmissionMiddleware

    inside = _Inside()
    door = AdmissionMiddleware(inside, limit=2, max_wait_sec=30)
    tasks = [asyncio.create_task(_call(door, f"/api/x/{n}")) for n in range(3)]
    await _settle()
    assert inside.entered == ["/api/x/0", "/api/x/1"], "the third waits at the door, holding nothing"

    # The first one's response STARTS - it may go on streaming for hours - and
    # that alone lets the third in.
    inside.answer("/api/x/0")
    await _settle()
    assert inside.entered == ["/api/x/0", "/api/x/1", "/api/x/2"]
    assert not tasks[0].done(), "still sending its body"

    for n in range(3):
        inside.answer(f"/api/x/{n}")
        inside.finish(f"/api/x/{n}")
    assert [m[0]["status"] for m in await asyncio.gather(*tasks)] == [200, 200, 200]


@pytest.mark.asyncio
async def test_a_request_that_waited_long_enough_is_told_busy_and_never_went_in():
    import asyncio
    import json

    from app.middleware.admission import AdmissionMiddleware

    inside = _Inside()
    door = AdmissionMiddleware(inside, limit=1, max_wait_sec=0.05)
    first = asyncio.create_task(_call(door, "/api/x/first"))
    await _settle()

    refused = await _call(door, "/api/x/second")

    assert inside.entered == ["/api/x/first"]
    start, body = refused
    assert start["status"] == 503
    assert dict(start["headers"])[b"retry-after"] == b"2"
    assert json.loads(body["body"]) == {
        "error": "The server is busy. Please try again in a moment.",
        "code": "SERVER_BUSY",
        "request_id": "rid-1",
    }
    inside.answer("/api/x/first")
    inside.finish("/api/x/first")
    await first


@pytest.mark.asyncio
async def test_a_failed_handler_gives_its_place_back():
    import asyncio

    from app.middleware.admission import AdmissionMiddleware

    inside = _Inside()
    door = AdmissionMiddleware(inside, limit=1, max_wait_sec=30)
    failing = asyncio.create_task(_call(door, "/api/x/boom"))
    waiting = asyncio.create_task(_call(door, "/api/x/next"))
    await _settle()
    assert inside.entered == ["/api/x/boom"]

    inside.answer("/api/x/boom")
    with pytest.raises(RuntimeError):
        await failing
    await _settle()
    assert inside.entered == ["/api/x/boom", "/api/x/next"]
    inside.answer("/api/x/next")
    inside.finish("/api/x/next")
    await waiting


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/health", "/assets/app.js", "/d/some-link"])
async def test_the_health_check_and_everything_that_is_not_the_api_never_queue(path):
    import asyncio

    from app.middleware.admission import AdmissionMiddleware

    inside = _Inside()
    door = AdmissionMiddleware(inside, limit=1, max_wait_sec=30)
    occupying = asyncio.create_task(_call(door, "/api/x/occupies"))
    await _settle()

    other = asyncio.create_task(_call(door, path))
    await _settle()

    assert inside.entered == ["/api/x/occupies", path]
    for p in ("/api/x/occupies", path):
        inside.answer(p)
        inside.finish(p)
    await asyncio.gather(occupying, other)


def test_the_app_puts_the_door_at_the_handlers_limit():
    (door,) = [m for m in main.app.user_middleware if m.cls.__name__ == "AdmissionMiddleware"]
    assert door.kwargs["limit"] == database.request_thread_limit()
    assert 0 < door.kwargs["max_wait_sec"] <= 30


@pytest.mark.asyncio
async def test_a_session_is_given_back_without_queueing_for_a_handlers_thread(monkeypatch):
    """`get_db` ended its session in the handlers' thread pool, so a finished
    request kept its connection while it queued for a thread. With every
    handler thread taken, ending a session must still go through at once."""
    import inspect

    import anyio

    from app import dependencies

    assert inspect.isasyncgenfunction(dependencies.get_db)

    ended: list[bool] = []
    real_end = dependencies._end_session

    def end(db, *, failed: bool) -> None:
        real_end(db, failed=failed)
        ended.append(failed)

    monkeypatch.setattr(dependencies, "_end_session", end)
    limiter = anyio.to_thread.current_default_thread_limiter()
    before = limiter.total_tokens
    holder = object()
    limiter.total_tokens = 1
    await limiter.acquire_on_behalf_of(holder)  # every handler thread is taken
    try:
        session = dependencies.get_db()
        await session.__anext__()
        with anyio.fail_after(5):
            await session.aclose()
    finally:
        limiter.release_on_behalf_of(holder)
        limiter.total_tokens = before
    assert ended == [False]
