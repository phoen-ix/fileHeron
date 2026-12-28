"""The JSON log shape is a project convention ("JSON one-line-per-event
logging"), and until now NOTHING pinned it - which is how `"ts": null,
"level": null` shipped on every line this app has ever logged, in every release.

The defect: python-json-logger's `BaseJsonFormatter.add_fields` writes every
field named in the format string as `record.__dict__.get(field)`. A LogRecord
has no `ts` and no `level` (it is `levelname`), so both keys already EXIST as
None by the time our subclass runs - and `setdefault` on an existing key is a
silent no-op. `logger` was correct only because it assigns.

Pinned GENERICALLY - against the format string the code actually installs,
rather than a hand-list of the two fields that happened to break. A future
`%(foo)s` with no LogRecord attribute and no explicit assignment is the same
bug and must fail here. Reading the configured formatter rather than restating
the format string is also what stops this test from passing on a re-derivation
of the thing it is supposed to check.
"""

from __future__ import annotations

import io
import json
import logging
import re

import pytest

from app.utils import logger as logger_mod
from app.utils.logger import configure_logging


@pytest.fixture
def logging_state():
    """configure_logging() mutates global logging state (it strips root
    handlers, which pytest also installs, and those of every library logger it
    names). Restore everything afterwards."""
    names = {"", *logger_mod._OWN_HANDLER_LOGGERS, *logger_mod._QUIET_LOGGERS}
    saved = {name: (list(lg.handlers), lg.propagate, lg.level) for name in names for lg in [logging.getLogger(name)]}
    yield
    for name, (handlers, propagate, level) in saved.items():
        lg = logging.getLogger(name)
        lg.handlers[:] = handlers
        lg.propagate = propagate
        lg.setLevel(level)


def _capture_root() -> io.StringIO:
    """Point the installed root handler(s) at a buffer and return it."""
    buf = io.StringIO()
    handlers = logging.getLogger().handlers
    assert handlers, "no root handler installed"
    for handler in handlers:
        assert isinstance(handler, logging.StreamHandler), handler
        handler.setStream(buf)
    return buf


def _configured_formatter() -> logging.Formatter:
    configure_logging()
    handlers = logging.getLogger().handlers
    assert len(handlers) == 1, f"expected exactly one root handler, got {handlers!r}"
    fmt = handlers[0].formatter
    assert fmt is not None
    return fmt


def _render(fmt: logging.Formatter, **kw) -> dict:
    record = logging.LogRecord(
        kw.get("name", "fileheron.audit"),
        kw.get("level", logging.ERROR),
        "/app/x.py",
        1,
        kw.get("msg", "audit"),
        None,
        None,
    )
    return json.loads(fmt.format(record))


def _declared_fields(fmt: logging.Formatter) -> list[str]:
    fields = getattr(fmt, "_required_fields", None)
    if not fields:
        fields = re.findall(r"%\((\w+)\)", fmt._fmt or "")
    assert fields, "could not read the formatter's declared fields"
    return list(fields)


def test_every_field_named_in_the_format_string_is_actually_populated(logging_state):
    """The generic invariant. Declaring a field in the format string and not
    assigning it emits the key as null - which is the whole bug."""
    fmt = _configured_formatter()
    declared = _declared_fields(fmt)
    payload = _render(fmt)

    for field in declared:
        assert field in payload, f"{field} declared in the format string but absent from the JSON"
        assert payload[field] is not None, (
            f"{field} is declared in the format string but emitted as null - "
            "assign it in _Formatter.add_fields (setdefault is a no-op, the "
            "parent already wrote the key as None)"
        )


def test_a_log_line_carries_a_real_timestamp_and_severity(logging_state):
    """The two that were broken in production, asserted on what the code
    produced rather than on a re-derivation of it."""
    fmt = _configured_formatter()
    payload = _render(fmt, level=logging.ERROR)

    assert payload["level"] == "ERROR"
    assert re.match(r"\d{4}-\d{2}-\d{2}", str(payload["ts"])), payload["ts"]
    assert payload["logger"] == "fileheron.audit"

    warning = _render(fmt, level=logging.WARNING)
    assert warning["level"] == "WARNING", "level must track the record, not be a constant"


def test_configure_logging_strips_arqs_own_handler(logging_state):
    """arq installs a StreamHandler on the `arq` logger, not on root, so the
    root-handler sweep cannot reach it and every worker event was emitted twice
    - once plain by arq, once JSON by root (~58k of 125k lines)."""
    arq = logging.getLogger("arq")
    arq.addHandler(logging.StreamHandler())
    assert arq.handlers

    configure_logging()

    assert arq.handlers == [], "arq's own handler survived - worker events will log twice"
    assert arq.propagate is True, "arq records must still reach the single root JSON handler"


def test_a_newline_in_a_logged_value_cannot_start_a_second_line(logging_state):
    """Why CodeQL's py/log-injection is switched off
    (.github/codeql/codeql-config.yml): every logging call in backend/app ends
    in the one root JSON handler, which escapes a newline inside a JSON string,
    so a user-supplied value cannot forge a line. Emitted through a real logger
    and captured from the installed handler, not the formatter alone - a
    plain-text handler added beside it fails here, and then the check has to
    come back on."""
    configure_logging()
    captured = []
    for handler in logging.getLogger().handlers:
        assert isinstance(handler, logging.StreamHandler), handler
        buf = io.StringIO()
        handler.setStream(buf)
        captured.append(buf)

    hostile = 'x\n{"level": "CRITICAL", "message": "forged"}\r\ny'
    log = logging.getLogger("fileheron.test_log_injection")
    log.warning("provider=%s", hostile, extra={"target_id": hostile})
    try:
        raise ValueError(hostile)
    except ValueError:
        log.exception("handler %s failed", hostile)

    for buf in captured:
        lines = buf.getvalue().splitlines()
        assert len(lines) == 2, f"two log calls must give two lines, got {lines!r}"
        warning, error = (json.loads(line) for line in lines)
        assert warning["message"] == f"provider={hostile}"
        assert warning["target_id"] == hostile
        assert error["message"] == f"handler {hostile} failed"
        assert hostile in error["exc_info"]


def _emit_library_lines() -> None:
    logging.getLogger("uvicorn.error").info(
        "Started server process [%d]", 1, extra={"color_message": "Started [\x1b[36m%d\x1b[0m]"}
    )
    logging.getLogger("arq.worker").info("Starting worker for %d functions", 30)
    logging.getLogger("fileheron.maintenance").warning("maintenance lifted")
    logging.getLogger("uvicorn.access").info('1.2.3.4 - "GET /x HTTP/1.1" 200')


def _lines(buf: io.StringIO) -> list[dict]:
    out = []
    for line in buf.getvalue().splitlines():
        entry = json.loads(line)  # a plain-text line fails here
        entry.pop("ts")
        out.append(entry)
    return out


def test_uvicorns_own_lines_are_json_too(logging_state):
    """uvicorn installs a handler on the `uvicorn` logger with propagation OFF,
    so replacing root's handlers never reached it: its start-up lines - and any
    traceback uvicorn prints itself - were plain text in a log that is
    documented as one JSON object per line. Set up the way uvicorn does it,
    then configured the way the app does it."""
    import logging.config

    import uvicorn.config

    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    assert logging.getLogger("uvicorn").handlers, "uvicorn's config installed no handler - the premise moved"

    configure_logging()
    buf = _capture_root()
    _emit_library_lines()

    for name in logger_mod._OWN_HANDLER_LOGGERS:
        assert logging.getLogger(name).handlers == [], f"{name} kept a handler of its own"
    lines = _lines(buf)
    assert [(e["logger"], e["level"]) for e in lines] == [
        ("uvicorn.error", "INFO"),
        ("arq.worker", "INFO"),
        ("fileheron.maintenance", "WARNING"),
    ], "one JSON line per event, and the access line stays quiet"
    assert lines[0]["message"] == "Started server process [1]"
    assert all("color_message" not in e for e in lines), "terminal colour codes leaked into the JSON"


# --- the worker's routine lines (promotion analysis F-008) -------------------

_START = "%6.2fs \u2192 %s(%s)%s"
_END = "%6.2fs \u2190 %s \u25cf %s"


def _worker_lines(level: str, emit) -> list[dict]:
    """What the worker's log holds after `emit(logger)` at `level`."""
    configure_logging(level)
    buf = _capture_root()
    emit(logging.getLogger("arq.worker"))
    return [json.loads(line) for line in buf.getvalue().splitlines()]


@pytest.fixture
def arq_worker_state(logging_state):
    lg = logging.getLogger("arq.worker")
    saved = (list(lg.filters), lg.level)
    yield
    lg.filters[:] = saved[0]
    lg.setLevel(saved[1])
    logging.getLogger().setLevel(logging.WARNING)


def test_an_uneventful_scheduled_run_writes_no_line(arq_worker_state):
    """The dispatcher and two tasks run every minute; each run wrote a start and
    an end line: about 12,000 routine lines a day on an idle instance."""

    def emit(lg):
        lg.info(_START, 0.01, "cron:cron_dispatch:1798:cron:cron_dispatch", "", "")
        lg.info(_END, 0.02, "cron:cron_dispatch:1798:cron:cron_dispatch", "{'enqueued': []}")
        lg.info(_START, 0.01, "abc123:announce_ready_shares", "", "")
        lg.info(_END, 0.03, "abc123:announce_ready_shares", "{'announced': 0, 'failed': 0}")
        lg.info(_END, 0.03, "abc124:drain_pending_update", "None")

    assert _worker_lines("INFO", emit) == []


def test_a_run_that_did_something_and_every_other_job_still_write_theirs(arq_worker_state):
    def emit(lg):
        lg.info(_START, 0.01, "abc1:expire_files", "", "")  # the start says nothing yet
        lg.info(_END, 0.40, "abc1:expire_files", "{'expired': 3, 'purged': 0}")
        lg.info(_END, 0.02, "abc2:cron_dispatch", "{'enqueued': ['expire_files']}")
        lg.info(_START, 0.01, "abc3:send_email_job", "", "")  # not a scheduled task
        lg.info(_END, 0.20, "abc3:send_email_job", "None")
        lg.info("recording health: %s", "j_complete=1")

    messages = [line["message"] for line in _worker_lines("INFO", emit)]
    assert len(messages) == 5, messages
    assert "expire_files" in messages[0] and "'expired': 3" in messages[0]
    assert "send_email_job" in messages[2] and "send_email_job" in messages[3]


def test_a_failure_is_never_quieter(arq_worker_state):
    def emit(lg):
        lg.warning("%6.2fs ! %s max retries %d exceeded", 0.1, "abc1:expire_files", 1)
        lg.error("%6.2fs \u2190 %s failed", 0.1, "abc1:expire_files")

    assert [line["level"] for line in _worker_lines("INFO", emit)] == ["WARNING", "ERROR"]


def test_the_routine_lines_are_there_at_debug(arq_worker_state):
    def emit(lg):
        lg.info(_START, 0.01, "abc123:announce_ready_shares", "", "")
        lg.info(_END, 0.03, "abc123:announce_ready_shares", "{'announced': 0}")

    lines = _worker_lines("DEBUG", emit)
    assert [line["level"] for line in lines] == ["DEBUG", "DEBUG"]


def test_the_message_shapes_are_the_ones_arq_logs():
    """The filter reads arq's own format strings; an arq that words them
    differently would make it match nothing, silently."""
    import inspect

    import arq.worker

    source = inspect.getsource(arq.worker)
    assert "'%6.2fs \u2192 %s(%s)%s'" in source
    assert "'%6.2fs \u2190 %s \u25cf %s'" in source


def test_configuring_twice_installs_one_filter(arq_worker_state):
    configure_logging()
    configure_logging()
    filters = [f for f in logging.getLogger("arq.worker").filters if isinstance(f, logger_mod._QuietScheduledRuns)]
    assert len(filters) == 1
