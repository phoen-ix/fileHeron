"""SQLAlchemy 2.0 engine + session factory + Base.

A route takes its Session from `app.dependencies.get_db`, which also opts it
into the one-read settings cache and is what the tests override:
    from app.dependencies import get_db
    @router.get(...)
    def handler(db: Session = Depends(get_db)):
        ...
"""

import logging

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool, QueuePool

from .config import settings

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_recycle=3600,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_POOL_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT_SEC,
)


@event.listens_for(engine, "connect")
def _fh_no_snapshot_write_conflicts(dbapi_conn, _record) -> None:
    """Since MariaDB 11.6.2 `innodb_snapshot_isolation` defaults to ON: under
    REPEATABLE READ, writing (or locking) a row another transaction changed
    after this one's first read fails with 1020 "Record has changed since last
    read". A request reads its user first, so revoking a share while the worker
    marked its last file clean answered 500. The code was written for the
    classic semantics - a write or a FOR UPDATE acts on the newest committed
    row, and the read-modify-writes that need it lock first - so each
    connection turns the check off. A server without the variable (1193,
    before 10.6.18) never had the check."""
    cur = dbapi_conn.cursor()
    try:
        cur.execute("SET SESSION innodb_snapshot_isolation = OFF")
    except Exception as exc:
        if getattr(exc, "args", (None,))[0] != 1193:
            raise
    finally:
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """All ORM models inherit from this."""


_AFTER_COMMIT_KEY = "_fh_after_commit"


def run_after_commit(db: Session, thunk) -> None:
    """Defer a non-transactional side-effect (e.g. enqueuing an email job,
    publishing an SSE event) until this session's NEXT successful commit; drop
    it on rollback. Prevents a rolled-back action from firing mail / pinging the
    bell for a row that never persisted - and stops the email worker from racing
    ahead of the producer's commit and finding no row (audit M8). `thunk` is a
    zero-arg callable."""
    db.info.setdefault(_AFTER_COMMIT_KEY, []).append(thunk)


_AFTER_RELEASE_KEY = "_fh_after_release"
_RELEASE_READY_KEY = "_fh_release_ready"


def run_after_release(db: Session, thunk) -> None:
    """Like `run_after_commit`, for a side-effect that needs a DATABASE
    CONNECTION OF ITS OWN: fired after this session's next successful commit
    AND after the session has given its connection back to the pool.

    `after_commit` fires while the session still holds its connection, so a
    thunk that opens a session there takes a SECOND one while the request keeps
    its first. With more requests at that point than the pool has connections,
    each holds one and waits for another until each gives up after the pool
    timeout: at 100 concurrent downloads the app answered nobody for minutes,
    its health check included (promotion analysis F-028; the thunk was the
    webhook fan-out, which runs after every download whether or not a webhook
    exists). SQLAlchemy closes the transaction's connections before it
    dispatches `after_transaction_end`, which is where these fire. Dropped on
    rollback. `thunk` is a zero-arg callable and must not use `db`."""
    db.info.setdefault(_AFTER_RELEASE_KEY, []).append(thunk)


_AFTER_ROLLBACK_KEY = "_fh_after_rollback"


def run_after_rollback(db: Session, thunk) -> None:
    """Register a COMPENSATING action for a side-effect that has already
    happened outside the transaction and cannot be rolled back with it.

    `run_after_commit` defers a side-effect until the data is durable. This is
    its mirror image, for the cases where the write must happen first: bytes
    landed on the storage backend before the row describing them was committed,
    so a rollback leaves a blob nothing references and no sweeper can find (the
    sweepers all walk DB rows). Cleared on a successful commit, fired on
    rollback (audit 2026-07-30). `thunk` is a zero-arg callable."""
    db.info.setdefault(_AFTER_ROLLBACK_KEY, []).append(thunk)


@event.listens_for(Session, "after_rollback")
def _fh_fire_after_rollback(session: Session) -> None:
    thunks = session.info.pop(_AFTER_ROLLBACK_KEY, None)
    if not thunks:
        return
    log = logging.getLogger("fileheron.after_rollback")
    for thunk in thunks:
        try:
            thunk()
        except Exception:
            log.exception("after-rollback compensation failed")


@event.listens_for(Session, "after_commit")
def _fh_fire_after_commit(session: Session) -> None:
    # A successful commit means the compensations are no longer wanted.
    session.info.pop(_AFTER_ROLLBACK_KEY, None)
    # What waits for the connection to be given back is now due: it fires in
    # `_fh_fire_after_release`, once this transaction has ended.
    released = session.info.pop(_AFTER_RELEASE_KEY, None)
    if released:
        session.info.setdefault(_RELEASE_READY_KEY, []).extend(released)
    thunks = session.info.pop(_AFTER_COMMIT_KEY, None)
    if not thunks:
        return
    log = logging.getLogger("fileheron.after_commit")
    for thunk in thunks:
        try:
            thunk()
        except Exception:
            log.exception("after-commit side-effect failed")


@event.listens_for(Session, "after_rollback")
def _fh_drop_after_commit(session: Session) -> None:
    session.info.pop(_AFTER_COMMIT_KEY, None)
    session.info.pop(_AFTER_RELEASE_KEY, None)


@event.listens_for(Session, "after_transaction_end")
def _fh_fire_after_release(session: Session, transaction) -> None:
    # Only the outermost transaction gives the connection back; a SAVEPOINT
    # ending inside it does not.
    if transaction.parent is not None:
        return
    thunks = session.info.pop(_RELEASE_READY_KEY, None)
    if not thunks:
        return
    log = logging.getLogger("fileheron.after_release")
    for thunk in thunks:
        try:
            thunk()
        except Exception:
            log.exception("after-release side-effect failed")


def request_thread_limit() -> int:
    """How many requests may run in the thread pool at once: fewer than the pool
    has connections, so that a handler which needs a second connection for a
    moment (an error-log row, a mail-log row) always finds one free and the
    handlers can never all hold one and wait for another. Starlette's own
    default is 40, above the 30 connections."""
    return max(4, settings.DB_POOL_SIZE + settings.DB_POOL_MAX_OVERFLOW - 5)


_probe_engine = None


def probe_latency_ms() -> float:
    """Ask the database for an answer on a connection OUTSIDE the app's pool,
    and return how long it took. Raises when it does not answer.

    The health check used a pooled connection, so with every connection busy it
    waited with everyone else, failed, and the container was reported unhealthy
    while the database was fine (promotion analysis F-028). Callers cache the
    result: this opens a connection of its own each time."""
    import time

    global _probe_engine
    # The engine the sessions are bound to (the suite rebinds them to its own).
    target = SessionLocal.kw.get("bind") or engine
    if target.dialect.name == "mysql":
        if _probe_engine is None or _probe_engine.url != target.url:
            _probe_engine = create_engine(target.url, poolclass=NullPool, connect_args={"connect_timeout": 3})
        target = _probe_engine
    t0 = time.monotonic()
    with target.connect() as conn:
        conn.exec_driver_sql("SELECT 1")
    return round((time.monotonic() - t0) * 1000, 2)


def pool_stats() -> dict | None:
    """Snapshot of the QueuePool: configured size, live overflow, and how many
    connections are currently checked out. None for pools that don't expose
    these (e.g. SQLite's). Surfaced by /api/health and /api/metrics so a
    pool-exhaustion problem is visible before it manifests as latency."""
    pool = engine.pool
    # size()/overflow()/checkedout() are QueuePool's, not the Pool base class's -
    # SQLite in the test harness uses StaticPool, which has none of them.
    if not isinstance(pool, QueuePool):
        return None
    try:
        return {
            "size": pool.size(),
            "overflow": pool.overflow(),
            "checked_out": pool.checkedout(),
        }
    except Exception:
        return None
