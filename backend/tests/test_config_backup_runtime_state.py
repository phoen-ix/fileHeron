"""A config backup carries configuration, not this instance's running state
(audit B6-10, B7-11).

Only a fixed list of runtime keys was left out, so every key written per task
or per check travelled: the dispatcher's clocks (`cron.<task>.last_run_at`,
written by `mark_ran`), the release cache (`release.*`) and the update hand-off
stamp. Restoring yesterday's backup put every clock back a day, so on the next
tick every daily task whose slot had passed ran at once - `auto_update`
included, installing from the backup's cached release at midday. A restored
hand-off stamp under 6 h old let the drain worker lift a maintenance window
the operator had opened for the restore. An import keeps this instance's own.
"""

from __future__ import annotations

import json
from datetime import timedelta

from app.models.app_setting import AppSetting
from app.services import config_backup as cb
from app.services import cron_schedule as cs
from app.services import maintenance
from app.services import release_check as rc
from app.services import settings as settings_svc
from app.utils.timeutil import utc_now
from tests.test_config_backup import _admin, _fresh_session

_TASK = "auto_update"


def _keys(db) -> set[str]:
    return {k for (k,) in db.query(AppSetting.key)}


def _with_runtime_state(db, *, when) -> set[str]:
    """Run the writers; returns the keys they wrote."""
    before = _keys(db)
    cs.mark_ran(db, _TASK, when)
    rc._write_cache(
        db,
        version="v9.9.9",
        published_at=when.isoformat(),
        body="notes",
        url="https://github.com/o/r/releases/tag/v9.9.9",
        prerelease=False,
        error=None,
        source=rc.DEFAULT_UPDATES_API_URL,
    )
    maintenance.set_handoff_at(db, when.isoformat())
    db.commit()
    return _keys(db) - before


def _export(db) -> bytes:
    return cb.build_backup(
        db, categories=["settings_branding"], secret_mode="exclude", passphrase=None, include_env=False
    )


def _exported_keys(raw: bytes) -> set[str]:
    return {r["key"] for r in json.loads(raw)["payload"]["settings_branding"]["app_settings"]}


def _state(db, keys: set[str]) -> dict[str, str]:
    return {r.key: r.value for r in db.query(AppSetting).filter(AppSetting.key.in_(keys))}


def test_the_export_leaves_the_running_state_out():
    src = _fresh_session()
    _admin(src)
    written = _with_runtime_state(src, when=utc_now())
    assert cs._key(_TASK, "last_run_at") in written, "the premise: the writers ran"
    assert rc.CacheKeys.LATEST_VERSION in written
    assert settings_svc.Keys.MAINTENANCE_UPDATE_HANDOFF_AT in written

    assert not written & _exported_keys(_export(src))


def test_an_import_keeps_this_instances_clocks_and_cache():
    src = _fresh_session()
    _admin(src)
    keys = _with_runtime_state(src, when=utc_now() - timedelta(days=1))
    raw = _export(src)
    # A backup from before the fix: it carries them.
    doc = json.loads(raw)
    doc["payload"]["settings_branding"]["app_settings"] += [
        {"key": k, "value": v, "is_encrypted": False} for k, v in _state(src, keys).items()
    ]

    tgt = _fresh_session()
    actor = _admin(tgt)
    _with_runtime_state(tgt, when=utc_now())
    before = _state(tgt, keys)
    summary = cb.apply_backup(
        tgt, parsed=cb.parse_backup(json.dumps(doc).encode(), passphrase=None), actor=actor, request=None
    )
    tgt.commit()

    assert _state(tgt, keys) == before
    # Every backup made before the fix carries them: nothing odd about the file.
    assert not any("transient" in w for w in summary.warnings), summary.warnings


def test_an_instance_with_no_clock_gets_none_from_the_backup():
    """A fresh rebuild: the dispatcher seeds a missing clock to "now", so no
    task fires the minute the import lands."""
    src = _fresh_session()
    _admin(src)
    keys = _with_runtime_state(src, when=utc_now() - timedelta(days=1))
    doc = json.loads(_export(src))
    doc["payload"]["settings_branding"]["app_settings"] += [
        {"key": k, "value": v, "is_encrypted": False} for k, v in _state(src, keys).items()
    ]

    tgt = _fresh_session()
    actor = _admin(tgt)
    cb.apply_backup(tgt, parsed=cb.parse_backup(json.dumps(doc).encode(), passphrase=None), actor=actor, request=None)
    tgt.commit()

    assert _state(tgt, keys) == {}
    assert cs.snapshot(tgt).last_runs[_TASK] is None


def test_every_clock_and_every_release_cache_key_is_state():
    """Read from the writers' own definitions, so a new task or a new cache key
    is covered without anyone remembering this module."""
    cache_keys = {v for k, v in vars(rc.CacheKeys).items() if not k.startswith("_")}
    assert cache_keys
    clocks = {cs._key(name, "last_run_at") for name in cs.REGISTRY}
    for key in cache_keys | clocks:
        assert cb._is_transient(key), key
    # And the task's configuration still travels.
    assert not cb._is_transient(cs._key(_TASK, "daily_time"))
    assert not cb._is_transient(cs._key(_TASK, "enabled"))
