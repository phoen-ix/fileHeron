"""The background worker says it is alive, and whoever asks can tell when it is not.

Nothing could (audit 2026-12-13). The worker container's healthcheck pinged
Redis from a process of its own, which stays green while arq hangs; the System
page probed the database, Redis and ClamAV; and every alarm and every mail is
sent BY the worker, so it cannot report its own death. A stopped worker meant no
mail, no scan release, no expiry, no automatic update - and silence.

`services/worker_liveness.py`: the dispatcher writes the time on every tick and
the worker at its start; the reader judges the age of that time.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.models.user import UserRole
from app.services import worker_liveness as wl
from app.utils.timeutil import utc_now

PASSWORD = "TestPassword123!"


def _beat_at(when: datetime) -> None:
    wl.get_redis().set(wl.HEARTBEAT_KEY, when.isoformat())


def test_a_beat_reads_as_ok_with_the_time_it_was_written():
    before = utc_now()
    wl.beat()
    state = wl.read()
    assert state["status"] == "ok" and state["error_type"] is None
    assert before <= datetime.fromisoformat(state["last_seen"]) <= utc_now()


@pytest.mark.parametrize(
    ("age_sec", "status"),
    [
        (0, "ok"),
        (wl.STALE_AFTER_SEC - 5, "ok"),
        (wl.STALE_AFTER_SEC + 5, "down"),
        (3 * 86400, "down"),
    ],
)
def test_the_verdict_is_the_age_of_the_last_beat(age_sec, status):
    when = utc_now() - timedelta(seconds=age_sec)
    _beat_at(when)
    state = wl.read()
    assert state["status"] == status
    # A stale beat still says WHEN: "down since Saturday 21:04", not a blank.
    assert state["last_seen"] == when.isoformat()


def test_no_beat_on_record_is_down_not_ok():
    assert wl.read() == {"status": "down", "error_type": None, "last_seen": None}


def test_the_key_outlives_the_threshold_by_far(monkeypatch):
    """Were the key to expire at the threshold, a dead worker would read as
    "never seen" instead of "last seen <time>"."""
    written: list[tuple[str, int | None]] = []

    class _Recording:
        def set(self, key, value, ex=None):
            written.append((key, ex))
            return True

    monkeypatch.setattr(wl, "get_redis", lambda: _Recording())
    wl.beat()
    assert written == [(wl.HEARTBEAT_KEY, wl._KEEP_SEC)]
    assert wl._KEEP_SEC >= 24 * 3600 > wl.STALE_AFTER_SEC


@pytest.mark.parametrize("raw", ["", "not a time", "2026-13-45T99:00:00", 42])
def test_a_value_that_is_no_time_is_down(raw):
    wl.get_redis().set(wl.HEARTBEAT_KEY, raw)
    assert wl.read() == {"status": "down", "error_type": None, "last_seen": None}


def test_an_aware_time_and_bytes_are_read_too():
    now = datetime.now(UTC)
    wl.get_redis().set(wl.HEARTBEAT_KEY, now.isoformat().encode())
    state = wl.read()
    assert state["status"] == "ok"
    assert datetime.fromisoformat(state["last_seen"]).tzinfo is None


def test_redis_not_answering_is_unknown_and_never_raises(monkeypatch):
    def refuse():
        raise ConnectionError("redis:6379 refused")

    monkeypatch.setattr(wl, "get_redis", refuse)
    wl.beat()  # must not raise: the tick that wanted to write it goes on
    assert wl.read() == {"status": "unknown", "error_type": "ConnectionError", "last_seen": None}


# --- who writes it -------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_dispatcher_beats_on_every_tick(db, monkeypatch):
    import app.workers.cron_dispatch as cd

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr(cd.job_queue, "aenqueue", _nothing)
    assert wl.read()["status"] == "down"
    await cd.cron_dispatch(None)
    assert wl.read()["status"] == "ok"


@pytest.mark.asyncio
async def test_the_dispatcher_beats_before_it_needs_the_database(monkeypatch):
    """The beat says "the worker's loop runs". With the database down the tick
    fails - and the worker is still alive, which the database probe beside it
    cannot say."""
    import app.workers.cron_dispatch as cd

    def no_database():
        raise RuntimeError("database is down")

    monkeypatch.setattr(cd, "SessionLocal", no_database)
    with pytest.raises(RuntimeError, match="database is down"):
        await cd.cron_dispatch(None)
    assert wl.read()["status"] == "ok"


@pytest.mark.asyncio
async def test_the_worker_beats_when_it_starts(monkeypatch):
    """The first tick is up to a minute away; an update that kept the worker
    stopped for longer than the threshold would show it down until then."""
    from app.workers import worker

    monkeypatch.setattr(worker, "configure_logging", lambda *_a, **_k: None)
    _beat_at(utc_now() - timedelta(hours=1))
    assert wl.read()["status"] == "down"
    assert worker.WorkerSettings.on_startup is worker.startup
    await worker.WorkerSettings.on_startup({})
    assert wl.read()["status"] == "ok"


# --- who reads it --------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/admin/system/status", "/api/admin/system/live"])
async def test_the_system_page_is_told(client, make_user, login_as, path):
    make_user(email="live@test.local", role=UserRole.admin)
    token, _ = await login_as("live@test.local", PASSWORD)
    headers = {"Authorization": f"Bearer {token}"}

    r = await client.get(path, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["live"]["worker"] == {"status": "down", "error_type": None, "last_seen": None}

    stopped = utc_now() - timedelta(hours=2)
    _beat_at(stopped)
    worker = (await client.get(path, headers=headers)).json()["live"]["worker"]
    assert worker == {"status": "down", "error_type": None, "last_seen": stopped.isoformat()}

    wl.beat()
    assert (await client.get(path, headers=headers)).json()["live"]["worker"]["status"] == "ok"


@pytest.mark.asyncio
async def test_a_stopped_worker_does_not_make_the_backend_unhealthy(client, monkeypatch):
    """`/api/health` is the backend container's own healthcheck and what the
    updater waits on: a stopped WORKER must not make the backend unhealthy, or
    an update would roll back over it. Asked of the route with no beat on
    record, and with a Redis that does not answer."""
    assert wl.read()["status"] == "down", "vacuity: no worker has beaten"
    r = await client.get("/api/health")
    assert (r.status_code, r.json()["status"]) == (200, "ok")
    assert "worker" not in r.text

    def refuse():
        raise ConnectionError("redis:6379 refused")

    monkeypatch.setattr(wl, "get_redis", refuse)
    r = await client.get("/api/health")
    assert (r.status_code, r.json()["status"]) == (200, "ok")


# --- the container healthcheck ---------------------------------------------------


def test_the_healthcheck_script_passes_on_a_fresh_beat(capsys):
    from scripts import worker_health

    wl.beat()
    assert worker_health.main() == 0
    assert capsys.readouterr().out == ""


def test_the_healthcheck_script_fails_and_says_why(capsys, monkeypatch):
    from scripts import worker_health

    assert worker_health.main() == 1
    assert "none on record" in capsys.readouterr().out

    stopped = utc_now() - timedelta(minutes=20)
    _beat_at(stopped)
    assert worker_health.main() == 1
    out = capsys.readouterr().out
    assert "stale" in out and stopped.isoformat() in out

    def refuse():
        raise TimeoutError("redis did not answer")

    monkeypatch.setattr(wl, "get_redis", refuse)
    assert worker_health.main() == 1
    assert "TimeoutError" in capsys.readouterr().out


def test_the_healthcheck_script_is_in_the_image_under_the_name_compose_asks_for():
    import pathlib

    import yaml

    root = pathlib.Path(__file__).resolve().parents[2]
    test = yaml.safe_load((root / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["worker"][
        "healthcheck"
    ]["test"]
    assert "scripts/worker_health.py" in json.dumps(test)
    assert (root / "backend" / "scripts" / "worker_health.py").is_file()
    dockerfile = (root / "docker" / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY backend/scripts ./scripts" in dockerfile, "the image no longer carries backend/scripts"
