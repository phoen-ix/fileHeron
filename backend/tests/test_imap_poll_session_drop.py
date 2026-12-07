"""A connection that drops mid-batch must not mark the rest of the batch as done.

The per-message boundary in `run_poll` skips a message it cannot ingest and moves
the highwater past it - right for a malformed mail, wrong when the SESSION died:
every remaining UID then raised the same `IMAP4.abort` / `OSError` /
`TimeoutError`, was counted as skipped, and the run committed the batch maximum
as `last_uid` and reported ok. Those mails were never ingested and never selected
again (audit 2026-12-06, B4-03). A session-level failure now ends the run as a
(transient) failure with the highwater where the last handled message left it.

That alone re-opened the wedge the per-message boundary closed: a message whose
FETCH drops the session EVERY time (a server BYE on a corrupt mail, a fetch that
always times out) ended every run at its UID, and inbound mail stopped until
someone deleted it on the server. The third consecutive drop on the same UID now
skips it like a parse failure - highwater past it, left on the server, audited
with its UID - and every failed run names the UID it dropped on.
"""

from __future__ import annotations

import errno
import imaplib
import ssl

import pytest

from app.services import imap_client
from app.services import imap_poll as imap_poll_svc
from app.services import settings as settings_svc


def _mail(n: int) -> bytes:
    return (
        f"From: sender@example.com\r\nTo: inbox@example.com\r\nSubject: mail {n}\r\n"
        f"Message-ID: <m{n}@example.com>\r\n\r\nbody {n}\r\n"
    ).encode()


class _DroppingSession:
    """Serves UIDs 1..n; from `drop_at` on, the connection is gone and every
    command raises what imaplib raises on a dead socket. With `only`, fetching
    `drop_at` itself is what kills it: the poison message."""

    def __init__(self, n: int, *, drop_at: int | None, exc: BaseException, only: bool = False):
        self._messages = {uid: _mail(uid) for uid in range(1, n + 1)}
        self._drop_at = drop_at
        self._exc = exc
        self._only = only
        self.message_count = n

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def select(self, _mailbox):
        return 1

    def search_uids_after(self, last_uid):
        return sorted(u for u in self._messages if u > last_uid)

    def _alive(self, uid):
        if self._drop_at is not None and (uid == self._drop_at if self._only else uid >= self._drop_at):
            raise self._exc

    def fetch_headers(self, uid):
        self._alive(uid)
        return None

    def fetch_raw(self, uid, *, max_bytes=None):
        self._alive(uid)
        return self._messages[uid]

    def mark_seen(self, uid):
        pass


class _FakeRedis:
    """The poll's own keys (its lock, the session-drop count), per test."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, key):
        self.store.pop(key, None)


@pytest.fixture
def poll(db, monkeypatch):
    redis = _FakeRedis()
    monkeypatch.setattr(imap_poll_svc, "get_redis", lambda: redis)
    monkeypatch.setattr(imap_poll_svc.imap_config, "is_enabled", lambda _db: True)

    class _Cfg:
        is_configured = True
        mailbox = "INBOX"

    monkeypatch.setattr(imap_poll_svc.imap_config, "resolve_imap_config", lambda _db: _Cfg())
    monkeypatch.setattr(imap_poll_svc.imap_config, "post_fetch_action", lambda _db: "mark_read")
    monkeypatch.setattr(imap_poll_svc.imap_config, "move_folder", lambda _db: "")
    ingested: list[int] = []

    def _ingest(_db, _parsed, *, uid, uidvalidity):
        ingested.append(uid)
        return object()

    monkeypatch.setattr(imap_poll_svc.inbound_mail, "ingest", _ingest)
    # An established mailbox: a first-ever poll that fails stores no UIDVALIDITY,
    # and the next one then starts over from UID 0 by design.
    settings_svc.set_value(db, key=settings_svc.Keys.IMAP_UIDVALIDITY, value="1", actor=None)
    db.commit()

    def _run(session):
        result = imap_poll_svc.run_poll(db=db, session_opener=lambda _cfg: session)
        db.expire_all()
        return result, int(settings_svc.get(db, settings_svc.Keys.IMAP_LAST_UID) or 0)

    _run.ingested = ingested
    return _run


@pytest.mark.parametrize(
    "exc",
    [
        imaplib.IMAP4.abort("socket error: EOF"),
        TimeoutError("timed out"),
        ConnectionResetError(104, "Connection reset by peer"),
        ssl.SSLEOFError(8, "EOF occurred in violation of protocol"),
    ],
    ids=["abort", "timeout", "reset", "tls-eof"],
)
def test_a_dropped_session_leaves_the_rest_of_the_batch_for_the_next_poll(poll, exc):
    result, last_uid = poll(_DroppingSession(6, drop_at=3, exc=exc))

    assert result["ok"] is False, result
    assert last_uid == 2, "the highwater ran past mail that was never fetched"
    assert poll.ingested == [1, 2]

    # The next poll, on a healthy connection, picks up exactly where it stopped.
    result, last_uid = poll(_DroppingSession(6, drop_at=None, exc=exc))
    assert result["ok"] is True, result
    assert poll.ingested == [1, 2, 3, 4, 5, 6]
    assert last_uid == 6


def test_a_timeout_is_reported_as_transient(poll):
    """So `is_outage` gives it the grace a missed cycle gets, instead of alerting."""
    result, _ = poll(_DroppingSession(3, drop_at=1, exc=TimeoutError("timed out")))

    assert result["ok"] is False
    assert result["transient"] is True


def _skipped_rows(db):
    from app.models.audit_log import AuditLog

    return db.query(AuditLog).filter(AuditLog.event_type == "inbound_message_skipped").all()


def test_a_message_that_drops_the_session_every_time_is_skipped_on_the_third_drop(poll, db):
    poison = _DroppingSession(3, drop_at=2, exc=imaplib.IMAP4.abort("socket error: EOF"), only=True)

    for run in (1, 2):
        result, last_uid = poll(poison)
        assert result["ok"] is False, result
        assert last_uid == 1, f"run {run} skipped the message early"
        assert "uid 2" in result["error"], "the failed run does not name the UID it dropped on"
    assert _skipped_rows(db) == []

    result, last_uid = poll(poison)
    assert result["ok"] is False, "the session still dropped on this run"
    assert last_uid == 2, "a third drop on the same UID still held every later mail back"

    result, last_uid = poll(poison)
    assert result["ok"] is True, result
    assert last_uid == 3
    assert poll.ingested == [1, 3], "the poison message was ingested, or mail after it was not"
    [row] = _skipped_rows(db)
    assert (row.target_type, row.target_id) == ("imap_message", "2")
    assert row.extra["reason"] == "session_dropped"
    assert row.extra["uidvalidity"] == 1


def test_drops_on_different_uids_skip_nothing(poll, db):
    """Control: only CONSECUTIVE drops on ONE message count - a connection that
    drops wherever it happens to be is a network fault, not a poison mail."""
    exc = imaplib.IMAP4.abort("socket error: EOF")
    for drop_at in (2, 2, 3, 3):
        result, _ = poll(_DroppingSession(4, drop_at=drop_at, exc=exc, only=True))
        assert result["ok"] is False

    result, last_uid = poll(_DroppingSession(4, drop_at=None, exc=exc))
    assert result["ok"] is True
    assert poll.ingested == [1, 2, 3, 4]
    assert _skipped_rows(db) == []


def test_a_skip_on_a_first_poll_is_kept(poll, db):
    """A first poll that fails stores no UIDVALIDITY, and the next run starts
    over from UID 0 - which would fetch the skipped message again, drop again,
    and wedge for good. The skip stores the UIDVALIDITY its highwater belongs to."""
    settings_svc.set_value(db, key=settings_svc.Keys.IMAP_UIDVALIDITY, value=None, actor=None)
    db.commit()
    poison = _DroppingSession(2, drop_at=1, exc=TimeoutError("timed out"), only=True)

    for _ in range(3):
        poll(poison)
    result, last_uid = poll(poison)

    assert result["ok"] is True, result
    assert (last_uid, poll.ingested) == (2, [2])


def test_a_message_the_server_refuses_is_still_skipped(poll):
    """Control: a per-message NO/BAD answer is not a dead session - the poll
    moves past it as before."""
    result, last_uid = poll(_DroppingSession(1, drop_at=1, exc=imaplib.IMAP4.error("FETCH failed: BAD")))

    assert result["ok"] is True
    assert result["skipped_messages"] == 1
    assert last_uid == 1


@pytest.mark.parametrize(
    "exc",
    [OSError(errno.ENOSPC, "No space left on device"), ConnectionResetError(104, "storage backend reset")],
    ids=["disk-full", "storage-reset"],
)
def test_an_os_error_from_ingest_is_not_a_dropped_session(poll, monkeypatch, db, exc):
    """Only the IMAP connection can drop the session. An OSError raised while
    STORING a message - a full disk, a reset from the object store - ended the
    run as a session drop: the rest of the batch waited for the next tick, the
    run reported a mailbox outage, and the skip was counted against the UID."""
    ingested: list[int] = []

    def _ingest(_db, _parsed, *, uid, uidvalidity):
        if uid == 2:
            raise exc
        ingested.append(uid)
        return object()

    monkeypatch.setattr(imap_poll_svc.inbound_mail, "ingest", _ingest)

    result, last_uid = poll(_DroppingSession(3, drop_at=None, exc=exc))

    assert result["ok"] is True, result
    assert result["skipped_messages"] == 1
    assert (last_uid, ingested) == (3, [1, 3])
    assert imap_poll_svc._SESSION_DROP_KEY not in imap_poll_svc.get_redis().store
    assert _skipped_rows(db) == []


class _Conn:
    def __init__(self, exc: BaseException):
        self._exc = exc

    def uid(self, *_args):
        raise self._exc


@pytest.mark.parametrize("exc", [imaplib.IMAP4.abort("socket error: EOF"), TimeoutError("timed out")])
def test_fetch_size_does_not_swallow_a_dead_session(exc):
    """`fetch_size` fails open on a server that declines RFC822.SIZE. Swallowing
    a dead connection as well hid the drop from the caller - and after a timeout
    imaplib's next command reads the stale reply to this one."""
    with pytest.raises(type(exc)):
        imap_client.ImapSession(_Conn(exc)).fetch_size(1)


def test_fetch_size_still_fails_open_on_a_refusal():
    assert imap_client.ImapSession(_Conn(imaplib.IMAP4.error("BAD"))).fetch_size(1) is None
