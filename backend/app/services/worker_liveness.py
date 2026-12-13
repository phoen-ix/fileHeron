"""Is the background worker running? A heartbeat it writes, read by whoever asks.

Nothing could tell. The worker's container healthcheck pinged Redis from a
process of its own, which stays green while arq itself hangs; `/api/health` and
the System page probe the database, Redis and ClamAV; and everything that raises
an alarm - `ops_check`, the cron failure reports, every queued mail - runs INSIDE
the worker, so it cannot report its own death. With it stopped or stuck no mail
leaves, no upload is released from scanning, nothing expires, no automatic
update runs, and the instance says nothing (audit 2026-12-13).

So the worker says "I am here": `cron_dispatch` writes the time into one key on
every tick (once a minute), and so does the worker's start. `read` compares that
time with now. The System page shows the answer beside the other live checks,
and `scripts/worker_health.py` is the worker container's healthcheck.

The verdict is the AGE of the value, never the key's absence: the key is kept
for a week so a worker that stopped on Saturday is still "last seen Saturday
21:04" on Monday, not an unexplained blank.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from ..redis_client import get_redis, sync
from ..utils.timeutil import to_naive_utc, utc_now

logger = logging.getLogger("fileheron.worker_liveness")

HEARTBEAT_KEY = "fh:worker:heartbeat"

# The dispatcher ticks once a minute, so five minutes is five missed ticks. Not
# two or three: a tracked job that does its database work on the event loop
# holds the dispatcher back for as long as it runs, and a large instance's
# nightly prune is not a dead worker. Past five minutes nothing else has run
# either - which is the state this exists to show.
STALE_AFTER_SEC = 300

# How long the key outlives the last beat (see the module docstring).
_KEEP_SEC = 7 * 86400


def beat() -> None:
    """Record that the worker's loop is running now. Never raises: a heartbeat
    that cannot be written must not stop the tick that wanted to write it."""
    try:
        get_redis().set(HEARTBEAT_KEY, utc_now().isoformat(), ex=_KEEP_SEC)
    except Exception:
        logger.warning("worker heartbeat: could not be written", exc_info=True)


def _parse(raw: Any) -> datetime | None:
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "replace")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return to_naive_utc(when) if when.tzinfo is not None else when


def read() -> dict[str, str | None]:
    """`{status, error_type, last_seen}`, the shape of the other live probes
    plus when the worker last ticked (naive UTC ISO, or None when it never did).

    `ok` while the last beat is at most `STALE_AFTER_SEC` old, `down` past that
    or with no beat on record, `unknown` when Redis could not be asked - then
    nobody knows, and the Redis probe beside this one says why. Never raises."""
    try:
        raw = sync(get_redis().get(HEARTBEAT_KEY))
    except Exception as e:
        logger.warning("worker heartbeat: could not be read", exc_info=True)
        return {"status": "unknown", "error_type": type(e).__name__, "last_seen": None}
    when = _parse(raw)
    if when is None:
        return {"status": "down", "error_type": None, "last_seen": None}
    age = (utc_now() - when).total_seconds()
    return {
        "status": "ok" if age <= STALE_AFTER_SEC else "down",
        "error_type": None,
        "last_seen": when.isoformat(),
    }
