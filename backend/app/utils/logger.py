"""Structured JSON logging setup. Every log line is one JSON object with at
minimum: ts, level, msg, logger. Where a request_id / user_id is in scope,
include those.
"""

from __future__ import annotations

import logging
import re
import sys

# `pythonjsonlogger.jsonlogger` was renamed to `pythonjsonlogger.json`
# in python-json-logger 4.x. Alias keeps the rest of this file using
# `jsonlogger.JsonFormatter` as before.
from pythonjsonlogger import json as jsonlogger


class _Formatter(jsonlogger.JsonFormatter):
    def add_fields(self, log_record, record, message_dict):
        super().add_fields(log_record, record, message_dict)
        # ASSIGN, never setdefault. The parent writes every field named in the
        # format string as `record.__dict__.get(field)`, and a LogRecord has no
        # `ts` and no `level` (it is `levelname`) - so both keys already exist
        # as None by the time we run, and setdefault is a silent no-op. That
        # shipped `"ts": null, "level": null` on every line the app ever logged,
        # leaving the stdout record - the only durable trace for anything that
        # never reaches error_log - with no timestamp and unfilterable by
        # severity. `logger` below was correct only because it assigns.
        log_record["ts"] = self.formatTime(record, self.datefmt)
        log_record["level"] = record.levelname
        log_record["logger"] = record.name
        # uvicorn passes a second copy of its message with terminal colour
        # codes in it (`extra={"color_message": ...}`) for its own formatter.
        log_record.pop("color_message", None)


_FORMAT = "%(ts)s %(level)s %(name)s %(message)s"

# Libraries that install a handler of their OWN, on their own logger, so
# replacing root's handlers does not reach it:
# - arq: a StreamHandler on `arq`, propagation on - every worker event was
#   emitted twice, once plain by arq and once JSON by root (~58k of the
#   worker's 125k lines);
# - uvicorn: one on `uvicorn` and one on `uvicorn.access`, propagation OFF - so
#   everything uvicorn logs itself, a traceback included, was plain text and
#   never JSON (measured on the reference host, 2026-11-29).
# Their records go to the one root handler, once.
#
# Four lines still escape, two per process, because each library logs them
# before the hook this is called from: uvicorn's "Started server process" and
# "Waiting for application startup.", and arq's "Starting worker for N
# functions" and its Redis line. Closing them means handing each its own log
# config on the command line (`uvicorn --log-config`, `arq --custom-log-dict`)
# - and a start command in docker-compose.yml must also run the PREVIOUS
# release's image, which a Rollback starts with the new compose file
# (docs/engineering/self-update.md), so it cannot arrive in one release.
_OWN_HANDLER_LOGGERS = ("arq", "uvicorn", "uvicorn.error", "uvicorn.access")
_QUIET_LOGGERS = ("uvicorn.access", "sqlalchemy.engine", "asyncio")


class _QuietScheduledRuns(logging.Filter):
    """Moves the start and end lines of an uneventful scheduled run to DEBUG.

    arq writes one INFO line when a job starts and one when it ends. The
    dispatcher and two tasks run every minute, so an idle instance wrote about
    12,000 such lines a day and the one line that mattered was hard to find
    (promotion analysis F-008). For a scheduled task - the registry's names and
    the dispatcher itself - the start line and an end line that reports nothing
    done are DEBUG now. Kept at INFO: an end line whose result carries a count
    above zero or a non-empty list, every other job (a mail, a scan), and
    everything arq says at WARNING or above - a failure is never quieter. The
    run itself is on record either way (`cron_runs`, the Scheduled tasks page).
    """

    # A count above zero, or a list with something in it, in arq's repr of the result.
    _DID_SOMETHING = re.compile(r"(?<![\w.])[1-9]\d*(?![\w.])|\[[^\]\s]")

    def __init__(self) -> None:
        super().__init__()
        self._names: frozenset[str] | None = None

    def _scheduled(self) -> frozenset[str]:
        if self._names is None:
            from ..services.cron_schedule import REGISTRY

            self._names = frozenset(REGISTRY) | {"cron_dispatch"}
        return self._names

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno != logging.INFO or not isinstance(record.msg, str):
            return True
        starts, ends = "\u2192" in record.msg, "\u2190" in record.msg
        args = record.args if isinstance(record.args, tuple) else ()
        if not (starts or ends) or len(args) < 2:
            return True
        # arq's `ref` is "<job id>:<function>"; a cron's function is "cron:<name>".
        if str(args[1]).rsplit(":", 1)[-1] not in self._scheduled():
            return True
        if ends and len(args) > 2 and self._DID_SOMETHING.search(str(args[2])):
            return True
        record.levelno, record.levelname = logging.DEBUG, "DEBUG"
        return logging.getLogger(record.name).isEnabledFor(logging.DEBUG)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_Formatter(_FORMAT))

    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.addHandler(handler)
    root.setLevel(level.upper())

    for name in _OWN_HANDLER_LOGGERS:
        own = logging.getLogger(name)
        for h in list(own.handlers):
            own.removeHandler(h)
        own.propagate = True

    for noisy in _QUIET_LOGGERS:
        logging.getLogger(noisy).setLevel("WARNING")

    # On the logger arq's worker writes through, once (configure_logging may run again).
    arq_worker = logging.getLogger("arq.worker")
    if not any(isinstance(f, _QuietScheduledRuns) for f in arq_worker.filters):
        arq_worker.addFilter(_QuietScheduledRuns())
