"""No "Aborted connection" in MariaDB's log on a deploy (v2.25.2).

Every update and restart of the reference instance left a burst of them
(2026-09-30 09:24, 10-02 06:57, 10-02 13:46): the entrypoint's readiness probe
was a bare TCP connect-and-close ("closed normally without authentication"), and
no process disposed its SQLAlchemy engine, so each pooled connection was dropped
at exit ("Got an error reading communication packets"). The probe now logs in
and closes; uvicorn, the arq worker and the bootstrap scripts dispose the engine.
"""

from __future__ import annotations

import pathlib

import pymysql
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from scripts import wait_for_db

_ENTRYPOINT = pathlib.Path(__file__).resolve().parents[2] / "docker" / "backend" / "entrypoint.sh"


class _FakeEngine:
    """Stands in for the probe's SQLAlchemy engine: records whether the
    connection was left (closed) and the engine disposed."""

    def __init__(self, refuse_with: int | None = None):
        self.refuse_with = refuse_with
        self.closed = False
        self.disposed = False

    def connect(self):
        if self.refuse_with is not None:
            orig = pymysql.err.OperationalError(self.refuse_with, "x")
            raise OperationalError("SELECT 1", {}, orig)
        engine = self

        class _Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                engine.closed = True
                return False

        return _Conn()

    def dispose(self):
        self.disposed = True


def test_the_probe_logs_in_and_closes(monkeypatch):
    fake = _FakeEngine()
    monkeypatch.setattr(wait_for_db, "create_engine", lambda *_a, **_k: fake)
    assert wait_for_db.probe() is True
    assert fake.closed, "a probe that does not close is the warning it exists to end"
    assert fake.disposed


def test_the_probe_uses_a_pool_that_really_closes(monkeypatch):
    seen = {}

    def _capture(url, **kw):
        seen.update(kw, url=url)
        return _FakeEngine()

    monkeypatch.setenv("DB_HOST", "db.internal")
    monkeypatch.setattr(wait_for_db, "create_engine", _capture)
    wait_for_db.probe()
    assert seen["poolclass"] is NullPool
    assert seen["url"].host == "db.internal" and seen["url"].drivername == "mysql+pymysql"


@pytest.mark.parametrize(
    ("code", "reachable"),
    [
        (2003, False),  # nothing listening (yet)
        (2013, False),  # dropped during the handshake: still starting
        (1045, True),  # access denied - the SERVER said so; alembic reports it next
        (1049, True),  # unknown database - likewise
    ],
)
def test_the_probe_waits_for_reachability_not_for_a_login(code, reachable, monkeypatch):
    fake = _FakeEngine(refuse_with=code)
    monkeypatch.setattr(wait_for_db, "create_engine", lambda *_a, **_k: fake)
    assert wait_for_db.probe() is reachable
    assert fake.disposed


def test_wait_for_db_gives_up_after_its_attempts(monkeypatch):
    calls = []
    monkeypatch.setattr(wait_for_db, "probe", lambda: calls.append(1) or False)
    monkeypatch.setattr(wait_for_db.time, "sleep", lambda _s: None)
    assert wait_for_db.main(["wait_for_db", "3"]) == 1
    assert len(calls) == 3
    monkeypatch.setattr(wait_for_db, "probe", lambda: True)
    assert wait_for_db.main(["wait_for_db", "3"]) == 0


def test_the_entrypoint_probes_with_a_login_not_a_bare_socket():
    text = _ENTRYPOINT.read_text()
    assert "python -m scripts.wait_for_db" in text
    assert "socket.socket()" not in text


class _Engine:
    def __init__(self):
        self.disposed = 0

    def dispose(self):
        self.disposed += 1


@pytest.mark.asyncio
async def test_uvicorn_shutdown_disposes_the_engine(monkeypatch):
    from app import main as main_mod
    from app.services import maintenance

    fake = _Engine()
    monkeypatch.setattr(main_mod, "engine", fake)
    monkeypatch.setattr(main_mod, "configure_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(maintenance, "clear_maintenance_after_update", lambda _db: None)
    async with main_mod.lifespan(main_mod.app):
        assert fake.disposed == 0
    assert fake.disposed == 1


@pytest.mark.asyncio
async def test_the_worker_disposes_the_engine_on_shutdown(monkeypatch):
    from app.workers import worker

    fake = _Engine()
    monkeypatch.setattr(worker, "engine", fake)
    assert worker.WorkerSettings.on_shutdown is worker.shutdown
    await worker.WorkerSettings.on_shutdown({})
    assert fake.disposed == 1


def test_create_admin_disposes_the_engine(monkeypatch):
    from scripts import create_admin

    fake = _Engine()
    monkeypatch.setattr(create_admin, "engine", fake)
    monkeypatch.setattr(create_admin, "bootstrap_admin_if_configured", lambda _db: None)
    assert create_admin.main() == 0
    assert fake.disposed == 1


# --- every script that opens a session closes the pool too ---------------------
#
# 2026-12-06 03:37:14 UTC, the reference host's MariaDB log: "Aborted connection
# ... user: 'fileheron_app' ... (Got an error reading communication packets)", the
# second `scripts/send_ops_alert.py` queued the alert for a failed restore drill.
# The two bootstrap scripts disposed the engine; the seven an operator or a unit
# runs by hand did not, so each run left the same warning the entrypoint's did.

_REPO = pathlib.Path(__file__).resolve().parents[2]
_SESSION_SCRIPTS = sorted(
    p
    for p in [*(_REPO / "backend" / "scripts").glob("*.py"), *(_REPO / "scripts").glob("*.py")]
    if "SessionLocal" in p.read_text(encoding="utf-8")
)


def _disposes_in_a_finally(tree) -> bool:
    import ast

    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        calls = {ast.unparse(n.func) for stmt in node.finalbody for n in ast.walk(stmt) if isinstance(n, ast.Call)}
        if "engine.dispose" in calls:
            return True
    return False


def test_the_scan_sees_the_scripts_it_is_about():
    names = {p.name for p in _SESSION_SCRIPTS}
    assert {
        "send_ops_alert.py",
        "create_admin.py",
        "reset_2fa.py",
        "set_password_link.py",
        "restore_validate.py",
    } <= names, names


@pytest.mark.parametrize("script", _SESSION_SCRIPTS, ids=lambda p: p.name)
def test_a_script_that_opens_a_session_disposes_the_engine(script):
    import ast

    tree = ast.parse(script.read_text(encoding="utf-8"))
    assert _disposes_in_a_finally(tree), (
        f"{script.name} opens a session and never calls engine.dispose() in a finally: "
        "its pooled connection is dropped at exit and MariaDB logs an aborted connection"
    )


def test_the_ops_alert_script_disposes_the_engine(monkeypatch):
    import io
    import sys

    from scripts import send_ops_alert

    fake = _Engine()
    monkeypatch.setattr(send_ops_alert, "engine", fake)
    monkeypatch.setattr(send_ops_alert.error_alert_svc, "send_to_configured_recipients", lambda _db, _payload: 2)
    monkeypatch.setattr(sys, "stdin", io.StringIO("journal excerpt\n"))
    assert send_ops_alert.main(["send_ops_alert", "--code", "BACKUP_FAILED", "--unit", "fileheron-backup.service"]) == 0
    assert fake.disposed == 1
