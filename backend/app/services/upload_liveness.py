"""One definition of "is this upload still going?".

Two consumers need that answer and they must not disagree:

  * `workers/cleanup_stale_uploads` reaps rows it judges dead - destructively,
    flipping the parent share to `failed`, a state with no un-fail path.
  * `services/transfer_activity.active_uploads` counts rows it judges alive, so
    the maintenance drain does not restart the stack mid-transfer.

Both used `files.created_at`, which is stamped at /api/uploads/init BEFORE the
first byte moves and is never refreshed - so both were really measuring "time
since this upload started". The sweeper therefore killed every transfer slower
than its cutoff, and the drain went blind to exactly the same transfers.

They also read the cutoff from different places: the sweeper through
`settings_registry.effective` (admin-tunable, live) and the drain straight off
`config.settings` (env only). An admin raising the knob to work around the
reaping moved one and not the other, silently. Both now come through here.

Liveness is `last_progress_at`, stamped by tusd's post-receive hook, which is
the only hook that fires while bytes are arriving. Readers COALESCE to
`created_at` so a row with no progress yet - a direct upload, or anything
written before the column existed - behaves exactly as it did before.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ..models.file import File
from ..redis_client import get_redis, sync
from ..utils.timeutil import utc_now

logger = logging.getLogger("fileheron.upload_liveness")


def stale_after_hours(db: Session) -> int:
    """The admin-tunable staleness window, in hours."""
    from . import settings_registry

    return max(1, int(settings_registry.effective(db, settings_registry.K.UPLOAD_STALE_AFTER_HOURS)))


def stale_cutoff(db: Session) -> datetime:
    """Rows whose last activity predates this are no longer making progress."""
    return utc_now() - timedelta(hours=stale_after_hours(db))


def last_activity() -> ColumnElement[datetime]:
    """SQL for "when did this row last show signs of life".

    Deliberately NOT filtered on `tus_upload_id IS NOT NULL`: `create_pending`
    sets state=uploading before tusd assigns an id, and a direct upload never
    gets one at all, so that filter would make every direct upload look dead to
    the sweeper and invisible to the drain.
    """
    return func.coalesce(File.last_progress_at, File.created_at)


# --- direct uploads in flight -------------------------------------------------
#
# A direct upload (POST /api/uploads/direct) has no `files` row until its whole
# body has been read - FastAPI parses the multipart form before any dependency
# or handler runs - so nothing in the database says it is in flight. The
# announce sweep's "nothing uploading, nothing new for 90 s" was then true for
# a share whose second file was still arriving: the recipients were told about
# the first file, and the late one was never announced (audit 2026-12, C2-04).
# A tus upload holds the announcement through its row, which exists from /init.
#
# So the route marks its uploader while the body arrives: a Redis sorted set
# per user, member = one upload, score = when the mark lapses. Refreshed as
# bytes arrive, so a mark left by a crashed process lapses on its own. Per
# uploader, not per share - the share id is inside the body - which holds only
# that user's other unannounced shares, and only while they are uploading.
#
# Best effort in both directions: without Redis the mark is simply absent and
# the sweep decides as it did before.
DIRECT_MARK_TTL_SEC = 120
DIRECT_MARK_REFRESH_SEC = 30


def _direct_key(user_id: int) -> str:
    return f"fh:upload:direct:{user_id}"


def _touch_direct(user_id: int, mark: str) -> None:
    r = get_redis()
    key = _direct_key(user_id)
    r.zadd(key, {mark: time.time() + DIRECT_MARK_TTL_SEC})
    r.expire(key, DIRECT_MARK_TTL_SEC)


def direct_upload_started(user_id: int) -> str | None:
    """Mark a direct upload of `user_id`'s as in flight. Returns the mark to
    pass on, or None when Redis is unavailable."""
    mark = uuid.uuid4().hex
    try:
        _touch_direct(user_id, mark)
    except Exception:
        logger.warning("upload_liveness: could not mark a direct upload in flight (redis)")
        return None
    return mark


def direct_upload_alive(user_id: int, mark: str) -> None:
    """Bytes are still arriving: push the mark's lapse out again."""
    try:
        _touch_direct(user_id, mark)
    except Exception:
        logger.warning("upload_liveness: could not refresh a direct-upload mark (redis)")


def direct_upload_finished(user_id: int, mark: str | None) -> None:
    if not mark:
        return
    try:
        get_redis().zrem(_direct_key(user_id), mark)
    except Exception:
        logger.warning("upload_liveness: could not clear a direct-upload mark (redis)")


def direct_upload_in_flight(user_id: int) -> bool:
    """True while `user_id` has a direct upload whose body is still arriving."""
    try:
        r = get_redis()
        key = _direct_key(user_id)
        r.zremrangebyscore(key, 0, time.time())
        return int(sync(r.zcard(key))) > 0
    except Exception:
        logger.warning("upload_liveness: could not read direct-upload marks (redis)")
        return False
