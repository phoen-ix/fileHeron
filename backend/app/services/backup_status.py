"""What the admin's status page says about backups.

A fresh install had no backup and nothing said so, and the one file no backup
holds - `.env`, whose JWT_SECRET every encrypted field hangs on - was mentioned
only on the encryption switch. Two facts are shown instead:

- when the last backup ran. `scripts/backup.sh` runs on the HOST and records
  each run in `data/updater/last_backup.json`, the one directory this process
  reads that the script can write. The file is written by something outside the
  app, so it is read as untrusted input: a regular file, a few hundred bytes,
  three fields of known types - anything else is "unknown", never an error.
- whether an admin has confirmed that a copy of `.env` is kept elsewhere
  (`ops.env_copy_confirmed_at`). About THIS install's file: a config import
  keeps the live value (`config_backup._TRANSIENT_SETTING_KEYS`).
"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models.user import User
from ..utils.timeutil import utc_now
from . import release_apply
from . import settings as settings_svc

LAST_BACKUP_FILE = "last_backup.json"
_MAX_BYTES = 4096
_NAME_MAX = 64
# A nightly backup that is two days old has missed a night.
STALE_AFTER = timedelta(hours=48)


def read_last_backup() -> dict | None:
    """`{"finished_at": naive-UTC datetime, "name": str, "offsite": bool | None}`
    for the last recorded run, or None when there is no usable record."""
    path = release_apply.STATE_DIR / LAST_BACKUP_FILE
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, _MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > _MAX_BYTES:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    finished_raw, name, offsite = data.get("finished_at"), data.get("name"), data.get("offsite")
    if not isinstance(finished_raw, str) or not isinstance(name, str) or len(name) > _NAME_MAX:
        return None
    if offsite is not None and not isinstance(offsite, bool):
        return None
    try:
        finished = datetime.strptime(finished_raw, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    return {"finished_at": finished, "name": name, "offsite": offsite}


def env_copy_confirmed_at(db: Session) -> datetime | None:
    raw = settings_svc.get(db, settings_svc.Keys.OPS_ENV_COPY_CONFIRMED_AT)
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def set_env_copy_confirmed(db: Session, *, confirmed: bool, actor: User) -> datetime | None:
    """Caller audits and commits."""
    when = utc_now().replace(microsecond=0) if confirmed else None
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.OPS_ENV_COPY_CONFIRMED_AT,
        value=when.isoformat() if when else None,
        actor=actor,
    )
    return when


def _iso(value: datetime | None) -> str | None:
    """Naive UTC, like every other time this API returns."""
    return value.isoformat() if value else None


def status(db: Session) -> dict:
    """The `backup` block of `/api/admin/system/status`."""
    last = read_last_backup()
    confirmed = env_copy_confirmed_at(db)
    return {
        "last": (
            {"finished_at": _iso(last["finished_at"]), "name": last["name"], "offsite": last["offsite"]}
            if last
            else None
        ),
        # None (never recorded) is stale too: the page says "no backup yet".
        "stale": last is None or utc_now() - last["finished_at"] > STALE_AFTER,
        "env_copy_confirmed_at": _iso(confirmed),
    }
