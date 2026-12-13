"""The worker container's healthcheck: is its heartbeat fresh?

Run by the `worker` service's healthcheck in docker-compose.yml:

    python scripts/worker_health.py        # exit 0 healthy, 1 not

It asks `app.services.worker_liveness.read`, the same answer the System page
shows, so the two cannot disagree. arq has no port to probe, and the check this
replaces pinged Redis from a process of its own: it said "Redis is reachable
from this container", which stays true while the worker itself hangs.

The compose file runs this only when the image carries it and falls back to
that ping otherwise. A Rollback starts the PREVIOUS release's image with the
newer compose file, and an image from before this script writes no heartbeat:
judged by its age, a rolled-back worker would read unhealthy for ever.

One line on stdout says why a check failed; `docker inspect` keeps it.
"""

from __future__ import annotations

# Match promote_user.py: make both `python scripts/<name>.py` (the form the
# healthcheck uses) and `python -m scripts.<name>` work.
import sys as _sys
from pathlib import Path as _Path

_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))

import logging  # noqa: E402
import sys  # noqa: E402

from app.services import worker_liveness  # noqa: E402


def main() -> int:
    state = worker_liveness.read()
    if state["status"] == "ok":
        return 0
    if state["status"] == "unknown":
        print(f"worker heartbeat could not be read: {state['error_type']}")
    elif state["last_seen"] is None:
        print("worker heartbeat: none on record - the worker has not ticked yet")
    else:
        print(
            f"worker heartbeat is stale: last tick {state['last_seen']} UTC, "
            f"more than {worker_liveness.STALE_AFTER_SEC} s ago"
        )
    return 1


if __name__ == "__main__":
    # `read` logs a traceback when Redis does not answer; every 30 seconds into
    # a healthcheck log of five entries, that would be all there is to see.
    logging.disable(logging.CRITICAL)
    sys.exit(main())
