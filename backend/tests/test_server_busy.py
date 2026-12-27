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
