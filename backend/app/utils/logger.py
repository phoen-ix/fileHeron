"""Structured JSON logging setup. Every log line is one JSON object with at
minimum: ts, level, msg, logger. Where a request_id / user_id is in scope,
include those.
"""

from __future__ import annotations

import logging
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
