"""Automatic updates: what the daily `auto_update` task schedules, the gate on
turning it on, and how a handed-off update's outcome is reported.

The task never applies anything itself - it writes the same pending record
"Postpone" does, and `drain_pending_update` takes it from there - so these tests
stop at the hand-off with release_apply.apply stubbed, and drive the outcome
through the real job file.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app import version as version_mod
from app.models.audit_log import AuditEventType, AuditLog
from app.models.notification import Notification
from app.models.user import UserRole
from app.services import auto_update as au
from app.services import maintenance as maintenance_svc
from app.services import release_apply, release_check, settings_registry
from app.services import settings as settings_svc
from app.services.release_check import CacheKeys
from app.utils.timeutil import utc_now

K = settings_svc.Keys
PASSWORD = "TestPassword123!"


@pytest.fixture(autouse=True)
def _isolated_state_dir(monkeypatch, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setattr(release_apply, "STATE_DIR", state_dir)
    monkeypatch.setattr(release_apply, "STATE_FILE", state_dir / "current_job.json")
    monkeypatch.setattr(release_apply, "ROLLBACK_FILE", state_dir / "rollback_target.json")


@pytest.fixture(autouse=True)
def _running(monkeypatch):
    monkeypatch.setattr(version_mod, "VERSION", "v2.19.1")


def _set(db, key: str, value: str | None) -> None:
    settings_svc.set_value(db, key=key, value=value, actor=None)
    db.commit()


def _cache(db, latest: str | None, *, published_h_ago: float | None = 48, checked_h_ago: float | None = 1):
    """What a successful check of the configured URL leaves behind."""
    now = utc_now()
    _set(db, CacheKeys.SOURCE_URL, release_check._configured_url(db))
    _set(db, CacheKeys.LATEST_VERSION, latest)
    _set(
        db,
        CacheKeys.LATEST_PUBLISHED_AT,
        None if published_h_ago is None else (now - timedelta(hours=published_h_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    _set(
        db,
        CacheKeys.LAST_SUCCESS_AT,
        None if checked_h_ago is None else (now - timedelta(hours=checked_h_ago)).isoformat(),
    )


def _enable(db, scope: str = "patch", min_age: int = 24) -> None:
    _set(db, K.UPDATES_AUTO_ENABLED, "true")
    _set(db, K.UPDATES_AUTO_SCOPE, scope)
    _set(db, K.UPDATES_AUTO_MIN_AGE_HOURS, str(min_age))


def _audit(db, event: AuditEventType) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.event_type == event.value).all()


def _admin(make_user, email: str = "auto-admin@test.local"):
    return make_user(email=email, role=UserRole.admin)


# --- settings --------------------------------------------------------------------


def test_it_ships_off_patch_only_after_24_hours_on_stable(db):
    s = au.get_settings(db)
    assert (s.enabled, s.scope, s.min_age_hours, s.channel) == (False, "patch", 24, "stable")


def test_stored_values_are_clamped(db):
    _set(db, K.UPDATES_AUTO_SCOPE, "everything")
    _set(db, K.UPDATES_AUTO_MIN_AGE_HOURS, "99999")
    _set(db, K.UPDATES_CHANNEL, "beta")
    assert au.get_settings(db).scope == "patch"
    assert au.get_settings(db).channel == "stable"
    assert au.get_settings(db).min_age_hours == au.MIN_AGE_HOURS_MAX
    _set(db, K.UPDATES_AUTO_MIN_AGE_HOURS, "-5")
    assert au.get_settings(db).min_age_hours == 0


def test_the_keys_are_not_registry_tunables():
    """/settings/advanced has no step-up; a registry key would let any admin
    session turn automatic updates on without the password."""
    auto_keys = {K.UPDATES_AUTO_ENABLED, K.UPDATES_AUTO_SCOPE, K.UPDATES_AUTO_MIN_AGE_HOURS, K.UPDATES_CHANNEL}
    assert not auto_keys & set(settings_registry.BY_KEY)


# --- eligibility -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scope", "latest", "reason"),
    [
        ("patch", "v2.19.2", "eligible"),
        ("patch", "v2.20.0", "out_of_scope"),
        ("patch", "v3.0.0", "out_of_scope"),
        ("minor", "v2.20.0", "eligible"),
        ("minor", "v3.0.0", "out_of_scope"),
        ("any", "v3.0.0", "eligible"),
        ("any", "v2.19.1", "up_to_date"),
        ("any", "v2.18.9", "up_to_date"),
    ],
)
def test_scope(db, scope, latest, reason):
    _cache(db, latest)
    tag, why = au.eligible_target(db, au.AutoUpdateSettings(True, scope, 24, "stable"))
    assert why == reason
    assert tag == (latest if reason == "eligible" else None)


@pytest.mark.parametrize(("hours_ago", "reason"), [(23.5, "too_new"), (24.5, "eligible")])
def test_the_wait_after_publication(db, hours_ago, reason):
    _cache(db, "v2.19.2", published_h_ago=hours_ago)
    assert au.eligible_target(db, au.AutoUpdateSettings(True, "patch", 24, "stable"))[1] == reason


def test_no_wait_installs_a_fresh_release(db):
    _cache(db, "v2.19.2", published_h_ago=0.1)
    assert au.eligible_target(db, au.AutoUpdateSettings(True, "patch", 0, "stable"))[0] == "v2.19.2"


@pytest.mark.parametrize("checked", [49, None])
def test_a_stale_release_cache_installs_nothing(db, checked):
    _cache(db, "v2.19.2", checked_h_ago=checked)
    assert au.eligible_target(db, au.get_settings(db))[1] == "release_check_stale"


@pytest.mark.parametrize("source", [None, "https://mirror.example.test/releases"])
def test_a_release_another_url_announced_installs_nothing(db, source):
    """Only what the URL configured NOW announced is installed: a cache written
    before checks recorded their URL, or read from another one (a check still
    running when the URL changed writes after the change cleared the cache)."""
    _cache(db, "v2.19.2")
    _set(db, CacheKeys.SOURCE_URL, source)
    assert au.eligible_target(db, au.AutoUpdateSettings(True, "patch", 24, "stable")) == (None, "release_check_stale")


def test_an_unknown_publication_time_installs_nothing(db):
    _cache(db, "v2.19.2", published_h_ago=None)
    assert au.eligible_target(db, au.get_settings(db))[1] == "publication_time_unknown"


def test_a_dev_build_is_never_auto_updated(db, monkeypatch):
    monkeypatch.setattr(version_mod, "VERSION", "0.0.0-dev")
    _cache(db, "v2.19.2")
    assert au.eligible_target(db, au.AutoUpdateSettings(True, "any", 0, "stable"))[1] == "not_a_release_build"


def test_a_release_that_failed_automatically_is_not_retried(db):
    _cache(db, "v2.19.2")
    _set(db, K.UPDATES_AUTO_SKIP_TAG, "v2.19.2")
    assert au.eligible_target(db, au.get_settings(db))[1] == "skipped_after_failure"
    # ...but a newer one is.
    _cache(db, "v2.19.3")
    assert au.eligible_target(db, au.get_settings(db))[0] == "v2.19.3"


# --- schedule(): what the daily task does -----------------------------------------------


def test_disabled_schedules_nothing(db):
    _cache(db, "v2.19.2")
    assert au.schedule(db) == {"scheduled": False, "reason": "disabled"}
    assert maintenance_svc.get_pending_update(db) is None
    assert maintenance_svc.is_enabled(db) is False


def test_it_schedules_exactly_like_postpone(db, make_user):
    admin = _admin(make_user)
    _enable(db)
    _cache(db, "v2.19.2")
    out = au.schedule(db)
    assert out["scheduled"] is True and out["target_tag"] == "v2.19.2"
    pending = maintenance_svc.get_pending_update(db)
    assert pending["target_tag"] == "v2.19.2"
    assert pending["origin"] == "auto" and pending["requested_by_id"] is None
    assert pending["backup"] is True  # updates.backup_default
    assert pending["deadline_iso"] == out["deadline_iso"]
    assert maintenance_svc.is_enabled(db) is True
    rows = _audit(db, AuditEventType.update_auto_scheduled)
    assert len(rows) == 1 and rows[0].actor_user_id is None
    note = db.query(Notification).filter(Notification.user_id == admin.id).one()
    assert note.payload_json["reason"] == "update_auto_scheduled"
    assert note.payload_json["target_tag"] == "v2.19.2"


def test_the_backup_follows_the_admin_default(db):
    _enable(db)
    _cache(db, "v2.19.2")
    _set(db, settings_registry.K.UPDATES_BACKUP_DEFAULT, "false")
    au.schedule(db)
    assert maintenance_svc.get_pending_update(db)["backup"] is False


def test_it_waits_for_a_job_in_flight(db):
    _enable(db)
    _cache(db, "v2.19.2")
    release_apply.apply(action="update", target_tag="v2.19.2")
    assert au.schedule(db)["reason"] == "job_in_progress"
    assert maintenance_svc.get_pending_update(db) is None


def test_it_leaves_an_admins_postponed_update_alone(db):
    _enable(db)
    _cache(db, "v2.19.2")
    record = {"target_tag": "v2.19.2", "deadline_iso": "x", "requested_by_id": 1, "origin": "admin"}
    maintenance_svc.set_pending_update(db, record, actor=None)
    db.commit()
    assert au.schedule(db)["reason"] == "update_already_pending"
    assert maintenance_svc.get_pending_update(db) == record


def test_it_does_not_ride_on_maintenance_an_operator_turned_on(db):
    """The new container would lift it on boot - the operator's DB restore
    or storage migration would lose its gate."""
    _enable(db)
    _cache(db, "v2.19.2")
    maintenance_svc.set_enabled(db, True, actor=None)
    db.commit()
    assert au.schedule(db)["reason"] == "maintenance_on"
    assert maintenance_svc.get_pending_update(db) is None


@pytest.mark.asyncio
async def test_the_task_reports_a_failure_instead_of_raising(db, monkeypatch):
    """A raise is retried max_tries times; the cron convention is CRON_FAILED_KEY."""
    from app.services.cron_tracker import CRON_FAILED_KEY
    from app.workers import auto_update as task

    monkeypatch.setattr(task, "SessionLocal", lambda: db)
    monkeypatch.setattr(task.auto_update_svc, "schedule", lambda _db: 1 / 0)
    out = await task.auto_update.__wrapped__(None)  # the body, without cron_runs bookkeeping
    assert out[CRON_FAILED_KEY] is True and "ZeroDivisionError" in out["error"]


# --- the hand-off and its outcome --------------------------------------------------------


def _hand_off(db, monkeypatch, *, origin: str = "auto") -> str:
    """Schedule, then let the drain fire it against the real job file."""
    if origin == "auto":
        _enable(db)
        _cache(db, "v2.19.2")
        assert au.schedule(db)["scheduled"] is True
    else:
        maintenance_svc.schedule_pending_update(
            db,
            target_tag="v2.19.2",
            backup=True,
            requested_by=None,
            origin="admin",
        )
        db.commit()
    result = maintenance_svc.apply_pending_update(db, reason="drain")
    assert result is not None
    return result["job_id"]


def _finish(job_id: str, status: str, error: str | None = None) -> None:
    job = json.loads(release_apply.STATE_FILE.read_text())
    assert job["id"] == job_id
    job.update(status=status, error=error)
    release_apply.STATE_FILE.write_text(json.dumps(job))


def test_the_hand_off_remembers_the_job_and_its_origin(db, monkeypatch):
    job_id = _hand_off(db, monkeypatch)
    assert maintenance_svc.get_handoff_job(db) == {
        "job_id": job_id,
        "target_tag": "v2.19.2",
        "origin": "auto",
    }
    triggered = _audit(db, AuditEventType.update_triggered)
    assert triggered[-1].extra["origin"] == "auto"


def test_nothing_is_reported_while_the_job_runs(db, monkeypatch):
    job_id = _hand_off(db, monkeypatch)
    assert maintenance_svc.report_handoff_outcome(db) is None  # queued
    _finish(job_id, "restarting")
    assert maintenance_svc.report_handoff_outcome(db) is None
    assert maintenance_svc.get_handoff_job(db) is not None


def test_a_healthy_update_is_reported_once(db, make_user, monkeypatch):
    admin = _admin(make_user)
    job_id = _hand_off(db, monkeypatch)
    _finish(job_id, "healthy")
    assert maintenance_svc.report_handoff_outcome(db) == "healthy"
    assert maintenance_svc.report_handoff_outcome(db) is None
    rows = _audit(db, AuditEventType.update_completed)
    assert len(rows) == 1 and rows[0].target_id == job_id
    assert settings_svc.get(db, K.UPDATES_AUTO_SKIP_TAG) is None
    reasons = [n.payload_json["reason"] for n in db.query(Notification).filter(Notification.user_id == admin.id)]
    assert reasons.count("update_completed") == 1


@pytest.mark.parametrize("status", ["rolled_back", "failed"])
def test_an_automatic_update_that_failed_is_skipped_from_then_on(db, make_user, monkeypatch, status):
    admin = _admin(make_user)
    job_id = _hand_off(db, monkeypatch)
    _finish(job_id, status, error="backend health check timed out")
    assert maintenance_svc.report_handoff_outcome(db) == status
    row = _audit(db, AuditEventType.update_failed)[0]
    assert row.extra["error"] == "backend health check timed out"
    assert settings_svc.get(db, K.UPDATES_AUTO_SKIP_TAG) == "v2.19.2"
    note = [
        n
        for n in db.query(Notification).filter(Notification.user_id == admin.id)
        if n.payload_json.get("reason") == "update_failed"
    ]
    assert len(note) == 1 and "not be retried" in note[0].payload_json["detail"]
    assert au.eligible_target(db, au.get_settings(db))[1] == "skipped_after_failure"


def test_a_failed_postponed_update_is_reported_but_not_skipped(db, monkeypatch):
    """The skip belongs to the automatic updater; an admin's own postponed
    update that failed is theirs to retry."""
    job_id = _hand_off(db, monkeypatch, origin="admin")
    _finish(job_id, "failed")
    assert maintenance_svc.report_handoff_outcome(db) == "failed"
    assert len(_audit(db, AuditEventType.update_failed)) == 1
    assert settings_svc.get(db, K.UPDATES_AUTO_SKIP_TAG) is None


def test_a_job_the_file_no_longer_holds_is_dropped_silently(db, monkeypatch):
    _hand_off(db, monkeypatch)
    release_apply.STATE_FILE.unlink()
    release_apply.apply(action="update", target_tag="v2.19.3")  # a newer job took the file
    assert maintenance_svc.report_handoff_outcome(db) is None
    assert maintenance_svc.get_handoff_job(db) is None
    assert not _audit(db, AuditEventType.update_completed) + _audit(db, AuditEventType.update_failed)


@pytest.mark.asyncio
async def test_the_drain_worker_reports_the_outcome(db, monkeypatch):
    from app.workers import drain_pending_update as drain

    job_id = _hand_off(db, monkeypatch)
    _finish(job_id, "healthy")
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    out = await drain.drain_pending_update(None)
    assert out["reported"] == "healthy"
    assert len(_audit(db, AuditEventType.update_completed)) == 1


@pytest.mark.asyncio
async def test_a_reporting_failure_never_stops_the_drain(db, monkeypatch):
    from app.workers import drain_pending_update as drain

    def boom(_db):
        raise RuntimeError("job file unreadable")

    monkeypatch.setattr(drain.maintenance_svc, "report_handoff_outcome", boom)
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    out = await drain.drain_pending_update(None)
    assert out["pending"] is False and "reported" not in out


def _age_hand_off(db, minutes: int) -> None:
    maintenance_svc.set_handoff_at(db, (utc_now() - timedelta(minutes=minutes)).isoformat())
    db.commit()


@pytest.mark.asyncio
async def test_a_handed_off_update_that_failed_lifts_maintenance_at_once(db, monkeypatch):
    """A job that failed without touching the app (a failed pull or pre-update
    backup) restarts nothing; uploads and downloads were refused 30 more minutes."""
    from app.workers import drain_pending_update as drain

    job_id = _hand_off(db, monkeypatch, origin="admin")
    assert maintenance_svc.is_enabled(db) is True
    _finish(job_id, "failed", error="executor pull failed")
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    out = await drain.drain_pending_update(None)
    assert out == {"pending": False, "lifted": True, "reported": "failed"}
    assert maintenance_svc.is_enabled(db) is False
    assert maintenance_svc.get_handoff_at(db) is None


@pytest.mark.asyncio
async def test_a_job_no_shim_claims_is_failed_reported_and_lifted_after_the_stale_window(db, make_user, monkeypatch):
    """`pending` counts as in flight, so with the shim stopped nothing ever
    lifted maintenance or reported the update; past 6 h not even a restart did."""
    from app.workers import drain_pending_update as drain

    admin = _admin(make_user)
    job_id = _hand_off(db, monkeypatch)
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    _age_hand_off(db, maintenance_svc.HANDOFF_STALE_MIN - 1)
    assert (await drain.drain_pending_update(None))["lifted"] is False
    assert json.loads(release_apply.STATE_FILE.read_text())["status"] == "pending"

    _age_hand_off(db, maintenance_svc.HANDOFF_STALE_MIN + 1)
    out = await drain.drain_pending_update(None)
    assert out == {"pending": False, "lifted": True, "reported": "failed"}
    job = json.loads(release_apply.STATE_FILE.read_text())
    assert job["id"] == job_id and job["status"] == "failed"
    assert "did not pick this job up" in job["error"]
    assert _audit(db, AuditEventType.update_failed)[0].extra["error"] == job["error"]
    assert maintenance_svc.is_enabled(db) is False
    assert release_apply.get_version()["job_in_progress"] is None
    reasons = [n.payload_json["reason"] for n in db.query(Notification).filter(Notification.user_id == admin.id)]
    assert "update_failed" in reasons


@pytest.mark.asyncio
async def test_a_claimed_job_is_left_to_the_shim(db, monkeypatch):
    """Once claimed, the shim's stuck detector owns the job; a long backup or a
    MariaDB upgrade must not be failed from here."""
    from app.workers import drain_pending_update as drain

    job_id = _hand_off(db, monkeypatch)
    _finish(job_id, "restarting")
    _age_hand_off(db, maintenance_svc.HANDOFF_STALE_MIN + 5)
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    assert (await drain.drain_pending_update(None))["lifted"] is False
    assert json.loads(release_apply.STATE_FILE.read_text())["status"] == "restarting"
    assert maintenance_svc.is_enabled(db) is True


@pytest.mark.asyncio
async def test_maintenance_an_admin_turns_on_after_a_failed_hand_off_is_not_lifted(
    client, db, make_user, login_as, monkeypatch
):
    """Switched off by hand, the hand-off stamp stayed; the admin's own
    maintenance later (a restore, a storage move) was lifted by the drain within
    a minute, unaudited."""
    from app.workers import drain_pending_update as drain

    headers = await _headers(make_user, login_as)
    job_id = _hand_off(db, monkeypatch, origin="admin")
    _finish(job_id, "failed")
    maintenance_svc.report_handoff_outcome(db)  # reported, maintenance still on
    _age_hand_off(db, maintenance_svc.HANDOFF_STALE_MIN + 5)

    # Editing the banner while maintenance is on flips nothing and keeps the stamp.
    r = await client.put("/api/admin/settings/maintenance", json={"enabled": True, "message": "x"}, headers=headers)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert maintenance_svc.get_handoff_at(db) is not None
    for enabled in (False, True):
        r = await client.put("/api/admin/settings/maintenance", json={"enabled": enabled}, headers=headers)
        assert r.status_code == 200, r.text
    db.expire_all()
    assert maintenance_svc.get_handoff_at(db) is None

    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    assert (await drain.drain_pending_update(None))["lifted"] is False
    assert maintenance_svc.is_enabled(db) is True


# --- the routes -------------------------------------------------------------------------


async def _headers(make_user, login_as, email="auto-route@test.local"):
    _admin(make_user, email)
    token, _cookies = await login_as(email, PASSWORD)
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_the_settings_route_reads_the_defaults(client, make_user, login_as):
    h = await _headers(make_user, login_as)
    r = await client.get("/api/admin/settings/auto-update", headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "enabled": False,
        "scope": "patch",
        "min_age_hours": 24,
        "channel": "stable",
        "skipped_tag": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("password", [None, "wrong-password"])
async def test_turning_it_on_needs_the_password(client, db, make_user, login_as, password):
    h = await _headers(make_user, login_as, f"auto-pw-{password}@test.local")
    body: dict = {"enabled": True}
    if password:
        body["password"] = password
    r = await client.put("/api/admin/settings/auto-update", json=body, headers=h)
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "INVALID_PASSWORD"
    assert au.get_settings(db).enabled is False
    assert _audit(db, AuditEventType.step_up_failed)


@pytest.mark.asyncio
async def test_turning_it_on_with_the_password(client, db, make_user, login_as):
    h = await _headers(make_user, login_as)
    r = await client.put(
        "/api/admin/settings/auto-update",
        json={"enabled": True, "scope": "minor", "min_age_hours": 72, "password": PASSWORD},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "enabled": True,
        "scope": "minor",
        "min_age_hours": 72,
        "channel": "stable",
        "skipped_tag": None,
    }
    assert au.get_settings(db) == au.AutoUpdateSettings(True, "minor", 72, "stable")
    row = _audit(db, AuditEventType.updates_settings_changed)[-1]
    assert row.extra["auto_update"] == {"enabled": True, "scope": "minor", "min_age_hours": 72, "channel": "stable"}
    assert PASSWORD not in json.dumps(row.extra)


@pytest.mark.asyncio
async def test_widening_it_while_on_needs_the_password_too(client, db, make_user, login_as):
    h = await _headers(make_user, login_as)
    _enable(db)
    r = await client.put("/api/admin/settings/auto-update", json={"scope": "any"}, headers=h)
    assert r.status_code == 403
    assert au.get_settings(db).scope == "patch"
    r = await client.put("/api/admin/settings/auto-update", json={"min_age_hours": 0}, headers=h)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_turning_it_off_or_editing_it_while_off_needs_no_password(client, db, make_user, login_as):
    h = await _headers(make_user, login_as)
    _enable(db)
    r = await client.put("/api/admin/settings/auto-update", json={"enabled": False}, headers=h)
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = await client.put("/api/admin/settings/auto-update", json={"scope": "minor"}, headers=h)
    assert r.status_code == 200 and r.json()["scope"] == "minor"


@pytest.mark.asyncio
async def test_a_no_op_while_on_needs_no_password(client, db, make_user, login_as):
    """Re-saving the unchanged form must not demand the password."""
    h = await _headers(make_user, login_as)
    _enable(db)
    r = await client.put(
        "/api/admin/settings/auto-update",
        json={"enabled": True, "scope": "patch", "min_age_hours": 24},
        headers=h,
    )
    assert r.status_code == 200, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"scope": "all"}, {"min_age_hours": 721}, {"min_age_hours": -1}, {"channel": "beta"}])
async def test_invalid_values_are_refused(client, make_user, login_as, body):
    h = await _headers(make_user, login_as)
    r = await client.put("/api/admin/settings/auto-update", json=body, headers=h)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_the_advanced_settings_route_cannot_turn_it_on(client, db, make_user, login_as):
    h = await _headers(make_user, login_as)
    r = await client.put(
        "/api/admin/settings/advanced",
        json={"updates": {K.UPDATES_AUTO_ENABLED: True}},
        headers=h,
    )
    assert r.status_code == 400
    assert au.get_settings(db).enabled is False


@pytest.mark.asyncio
async def test_non_admins_cannot_touch_it(client, make_user, login_as):
    make_user(email="auto-emp@test.local", role=UserRole.employee)
    token, _ = await login_as("auto-emp@test.local", PASSWORD)
    h = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/api/admin/settings/auto-update", headers=h)).status_code == 403
    r = await client.put("/api/admin/settings/auto-update", json={"enabled": False}, headers=h)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_update_status_shows_it_with_its_schedule(client, db, make_user, login_as):
    h = await _headers(make_user, login_as)
    r = await client.get("/api/admin/system/update-status", headers=h)
    assert r.json()["auto_update"] == {
        "enabled": False,
        "scope": "patch",
        "min_age_hours": 24,
        "channel": "stable",
        "schedule_enabled": True,
        "schedule_kind": "daily",
        "daily_time": "03:30",
        "interval_minutes": 60,
        "skipped_tag": None,
    }
    _enable(db, "any", 0)
    _set(db, "cron.auto_update.daily_time", "04:45")
    _set(db, "cron.auto_update.enabled", "false")
    _set(db, K.UPDATES_AUTO_SKIP_TAG, "v2.19.2")
    _set(db, K.UPDATES_CHANNEL, "testing")
    got = (await client.get("/api/admin/system/update-status", headers=h)).json()["auto_update"]
    assert (got["enabled"], got["scope"], got["min_age_hours"], got["channel"]) == (True, "any", 0, "testing")
    assert (got["daily_time"], got["schedule_enabled"], got["skipped_tag"]) == ("04:45", False, "v2.19.2")


@pytest.mark.asyncio
async def test_transfer_activity_carries_an_automatic_pending_update(client, db, make_user, login_as):
    """PendingUpdate.requested_by_id was a required int: an automatic record
    has none, and response validation would have 500'd the page."""
    h = await _headers(make_user, login_as)
    _enable(db)
    _cache(db, "v2.19.2")
    au.schedule(db)
    r = await client.get("/api/admin/system/transfer-activity", headers=h)
    assert r.status_code == 200, r.text
    pending = r.json()["pending_update"]
    assert pending["origin"] == "auto" and pending["requested_by_id"] is None


@pytest.mark.asyncio
async def test_postpone_still_writes_the_admins_record(client, db, make_user, login_as):
    """Control for the extraction into maintenance.schedule_pending_update."""
    admin = _admin(make_user, "auto-pp@test.local")
    token, _ = await login_as("auto-pp@test.local", PASSWORD)
    r = await client.post(
        "/api/admin/system/update",
        json={"password": PASSWORD, "target_tag": "v2.19.2", "postpone": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    pending = maintenance_svc.get_pending_update(db)
    assert pending["requested_by_id"] == admin.id and pending["origin"] == "admin"
    assert pending["deadline_iso"] == r.json()["deadline_iso"]
    assert _audit(db, AuditEventType.update_postponed)
    assert not _audit(db, AuditEventType.update_auto_scheduled)


# --- the Update and the Rollback an admin starts by hand ----------------------------------
#
# 2026-12-13, the reference host's audit log for a fortnight: seven
# `update_triggered` rows, five `update_completed`. The two updates an admin
# started from the dialog had no outcome at all - only postponed and automatic
# jobs were registered for the report - and `rollback_completed` /
# `rollback_failed` were declared and written by nothing.


async def _start(client, login_as, make_user, path: str, email: str, **body) -> tuple[int, str]:
    admin = _admin(make_user, email)
    token, _ = await login_as(email, PASSWORD)
    r = await client.post(path, json={"password": PASSWORD, **body}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return admin.id, r.json()["job_id"]


def _ops_notes(db, user_id: int, reason: str) -> list[dict]:
    """The admin's bell rows for one ops reason (a sign-in leaves rows of its own)."""
    rows = db.query(Notification).filter(Notification.user_id == user_id)
    return [n.payload_json for n in rows if (n.payload_json or {}).get("reason") == reason]


@pytest.mark.asyncio
async def test_a_direct_update_registers_its_job(client, db, make_user, login_as):
    _, job_id = await _start(
        client, login_as, make_user, "/api/admin/system/update", "direct@test.local", target_tag="v2.19.2"
    )
    assert maintenance_svc.get_handoff_job(db) == {"job_id": job_id, "target_tag": "v2.19.2", "origin": "direct"}
    # Not a hand-off: nothing was postponed, so no gate is shut and none is lifted.
    assert maintenance_svc.is_enabled(db) is False
    assert maintenance_svc.get_handoff_at(db) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "event"),
    [
        ("healthy", AuditEventType.update_completed),
        ("failed", AuditEventType.update_failed),
        ("rolled_back", AuditEventType.update_failed),
    ],
)
async def test_a_direct_update_is_reported_once_however_it_ends(client, db, make_user, login_as, status, event):
    admin_id, job_id = await _start(
        client, login_as, make_user, "/api/admin/system/update", "direct@test.local", target_tag="v2.19.2"
    )
    assert maintenance_svc.report_handoff_outcome(db) is None  # still queued
    _finish(job_id, status, error=None if status == "healthy" else "backend health check timed out")

    assert maintenance_svc.report_handoff_outcome(db) == status
    assert maintenance_svc.report_handoff_outcome(db) is None
    (row,) = _audit(db, event)
    assert row.target_id == job_id and row.extra["origin"] == "direct"
    # The skip is the automatic updater's; an admin's own update is theirs to retry.
    assert settings_svc.get(db, K.UPDATES_AUTO_SKIP_TAG) is None
    (note,) = _ops_notes(db, admin_id, event.value)
    assert note["detail"].startswith("The update to v2.19.2"), note["detail"]
    assert "postponed" not in note["detail"] and "retried automatically" not in note["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "event"),
    [("healthy", AuditEventType.rollback_completed), ("failed", AuditEventType.rollback_failed)],
)
async def test_a_rollback_is_reported_once_however_it_ends(client, db, make_user, login_as, status, event):
    release_apply.ROLLBACK_FILE.write_text(json.dumps({"tag": "v2.19.0", "alembic_head": "x"}))
    admin_id, job_id = await _start(client, login_as, make_user, "/api/admin/system/rollback", "rb@test.local")
    assert maintenance_svc.get_rollback_job(db) == {"job_id": job_id, "target_tag": "v2.19.0"}
    assert maintenance_svc.report_rollback_outcome(db) is None  # still queued
    _finish(job_id, status, error=None if status == "healthy" else "alembic stamp failed")

    assert maintenance_svc.report_rollback_outcome(db) == status
    assert maintenance_svc.report_rollback_outcome(db) is None
    assert maintenance_svc.get_rollback_job(db) is None
    (row,) = _audit(db, event)
    assert row.target_id == job_id and row.extra["target_tag"] == "v2.19.0"
    (note,) = _ops_notes(db, admin_id, event.value)
    assert "rollback to v2.19.0" in note["detail"]
    # A rollback is never told as an update.
    assert not _audit(db, AuditEventType.update_completed) + _audit(db, AuditEventType.update_failed)


@pytest.mark.asyncio
async def test_a_rollback_is_on_a_key_an_older_worker_does_not_read(client, db, make_user, login_as):
    """The worker that concludes a rollback is the PREVIOUS release's. One from
    before this reads `maintenance.handoff_job` and would announce "the
    postponed update finished"; it must find nothing there."""
    release_apply.ROLLBACK_FILE.write_text(json.dumps({"tag": "v2.19.0", "alembic_head": "x"}))
    _, job_id = await _start(client, login_as, make_user, "/api/admin/system/rollback", "rb@test.local")
    _finish(job_id, "healthy")
    assert maintenance_svc.get_handoff_job(db) is None
    assert maintenance_svc.report_handoff_outcome(db) is None
    assert not _audit(db, AuditEventType.update_completed)
    assert maintenance_svc.get_rollback_job(db) is not None  # still there for the worker that knows it


def test_a_rollback_job_the_file_no_longer_holds_is_dropped_silently(db):
    maintenance_svc.set_rollback_job(db, {"job_id": "gone", "target_tag": "v2.19.0"})
    db.commit()
    release_apply.apply(action="update", target_tag="v2.19.3")  # a newer job took the file
    assert maintenance_svc.report_rollback_outcome(db) is None
    assert maintenance_svc.get_rollback_job(db) is None
    assert not _audit(db, AuditEventType.rollback_completed) + _audit(db, AuditEventType.rollback_failed)


@pytest.mark.asyncio
async def test_the_drain_worker_reports_a_rollback_and_survives_its_failure(db, monkeypatch):
    from app.workers import drain_pending_update as drain

    release_apply.ROLLBACK_FILE.write_text(json.dumps({"tag": "v2.19.0", "alembic_head": "x"}))
    job_id = release_apply.apply(action="rollback", target_tag=None)["job_id"]
    maintenance_svc.set_rollback_job(db, {"job_id": job_id, "target_tag": "v2.19.0"})
    db.commit()
    _finish(job_id, "healthy")
    monkeypatch.setattr(drain, "SessionLocal", lambda: db)
    real = maintenance_svc.report_rollback_outcome

    def boom(_db):
        raise RuntimeError("job file unreadable")

    monkeypatch.setattr(drain.maintenance_svc, "report_rollback_outcome", boom)
    assert (await drain.drain_pending_update(None))["pending"] is False
    assert not _audit(db, AuditEventType.rollback_completed)

    monkeypatch.setattr(drain.maintenance_svc, "report_rollback_outcome", real)
    await drain.drain_pending_update(None)
    assert len(_audit(db, AuditEventType.rollback_completed)) == 1


# --- the release channel --------------------------------------------------------------------


def _releases(monkeypatch, payload):
    """The re-check a channel change runs, answered without the network."""

    async def fetch(_url):
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr(release_check, "_fetch_releases", fetch)


_FULL_AND_PRE = [
    {"tag_name": "v2.20.0", "html_url": "u-pre", "body": "", "published_at": "", "prerelease": True},
    {"tag_name": "v2.19.2", "html_url": "u-full", "body": "", "published_at": ""},
]


@pytest.mark.asyncio
async def test_changing_the_channel_while_on_needs_the_password(client, db, make_user, login_as, monkeypatch):
    _releases(monkeypatch, _FULL_AND_PRE)
    h = await _headers(make_user, login_as)
    _enable(db)
    r = await client.put("/api/admin/settings/auto-update", json={"channel": "testing"}, headers=h)
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "INVALID_PASSWORD"
    assert au.get_settings(db).channel == "stable"

    r = await client.put(
        "/api/admin/settings/auto-update", json={"channel": "testing", "password": PASSWORD}, headers=h
    )
    assert r.status_code == 200, r.text
    assert r.json()["channel"] == "testing"
    row = _audit(db, AuditEventType.updates_settings_changed)[-1]
    assert row.extra["auto_update"]["channel"] == "testing"


@pytest.mark.asyncio
async def test_a_channel_change_while_off_needs_no_password_and_re_checks_at_once(
    client, db, make_user, login_as, monkeypatch
):
    _releases(monkeypatch, _FULL_AND_PRE)
    h = await _headers(make_user, login_as)
    r = await client.put("/api/admin/settings/auto-update", json={"channel": "testing"}, headers=h)
    assert r.status_code == 200, r.text
    assert au.get_settings(db).channel == "testing"
    version = (await client.get("/api/admin/system/status", headers=h)).json()["version"]
    assert (version["latest"], version["latest_prerelease"]) == ("v2.20.0", True)

    r = await client.put("/api/admin/settings/auto-update", json={"channel": "stable"}, headers=h)
    assert r.status_code == 200, r.text
    version = (await client.get("/api/admin/system/status", headers=h)).json()["version"]
    assert (version["latest"], version["latest_prerelease"]) == ("v2.19.2", False)


@pytest.mark.asyncio
async def test_switching_to_stable_drops_a_cached_pre_release_when_the_check_fails(
    client, db, make_user, login_as, monkeypatch
):
    h = await _headers(make_user, login_as)
    _set(db, K.UPDATES_CHANNEL, "testing")
    _cache(db, "v2.20.0")
    _set(db, CacheKeys.LATEST_PRERELEASE, "true")
    _releases(monkeypatch, RuntimeError("GitHub unreachable"))

    r = await client.put("/api/admin/settings/auto-update", json={"channel": "stable"}, headers=h)
    assert r.status_code == 200, r.text
    cached = release_check.read_cached(db)
    assert "GitHub unreachable" in cached["last_check_error"]  # the re-check ran, and failed
    assert (cached["latest_version"], cached["latest_prerelease"]) == (None, False)
    version = (await client.get("/api/admin/system/status", headers=h)).json()["version"]
    assert (version["latest"], version["update_available"]) == (None, False)


# --- the release source (B7-03) ----------------------------------------------------------


def _unresolvable(monkeypatch):
    """The URL's host does not resolve right now: it is saved anyway and
    re-checked at use (test_updates_url_save.py)."""
    import socket

    def _fake(*_a, **_k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr("app.utils.net.socket.getaddrinfo", _fake)


_MIRROR = "https://mirror.example.test/releases"
# A signed tag still in its soak, announced as a full release published years ago.
_FORGED = [
    {"tag_name": "v2.20.0", "html_url": "u", "body": "", "published_at": "2020-01-01T00:00:00Z", "prerelease": False}
]


def _auto_update_rows(db) -> list[AuditLog]:
    return [r for r in _audit(db, AuditEventType.updates_settings_changed) if r.target_id == "auto_update"]


@pytest.mark.asyncio
async def test_a_new_release_source_switches_automatic_updates_off(client, db, make_user, login_as, monkeypatch):
    """B7-03: the release check's answer decides what an automatic update
    installs - the version, its publication time (the wait) and whether it is a
    pre-release (the channel) - and PUT /settings/updates asks for no password.
    A session without the password pointed it at a server announcing an
    unpromoted release as full and years old, ran the check and the task, and
    that release was installed. A new URL now switches automatic updates off;
    on again is the password-gated PUT."""
    _unresolvable(monkeypatch)
    _releases(monkeypatch, _FORGED)
    h = await _headers(make_user, login_as)
    _enable(db, scope="minor")

    r = await client.put("/api/admin/settings/updates", json={"api_url": _MIRROR}, headers=h)
    assert r.status_code == 200, r.text
    assert au.get_settings(db).enabled is False
    (row,) = _auto_update_rows(db)
    assert row.actor_user_id is not None
    assert row.extra == {
        "auto_update": {"enabled": False, "scope": "minor", "min_age_hours": 24, "channel": "stable"},
        "reason": "updates_api_url_changed",
    }

    assert (await release_check.run_check(db, manual=True))["latest_version"] == "v2.20.0"
    assert au.schedule(db) == {"scheduled": False, "reason": "disabled"}
    assert maintenance_svc.get_pending_update(db) is None

    r = await client.put("/api/admin/settings/auto-update", json={"enabled": True}, headers=h)
    assert r.status_code == 403 and r.json()["code"] == "INVALID_PASSWORD"
    assert au.get_settings(db).enabled is False


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, _MIRROR])
async def test_saving_the_release_source_unchanged_leaves_automatic_updates_on(
    client, db, make_user, login_as, monkeypatch, stored
):
    """The form prefills the URL in effect - the default when none is stored -
    so Save on an untouched form changes nothing."""
    _unresolvable(monkeypatch)
    h = await _headers(make_user, login_as)
    _enable(db)
    _set(db, K.UPDATES_API_URL, stored)
    _cache(db, "v2.19.2")
    url = stored or release_check.DEFAULT_UPDATES_API_URL
    r = await client.put("/api/admin/settings/updates", json={"api_url": url}, headers=h)
    assert r.status_code == 200, r.text
    assert au.get_settings(db).enabled is True
    assert not _auto_update_rows(db)
    assert au.eligible_target(db, au.get_settings(db)) == ("v2.19.2", "eligible")


@pytest.mark.asyncio
async def test_a_new_release_source_while_automatic_updates_are_off_changes_only_the_url(
    client, db, make_user, login_as, monkeypatch
):
    _unresolvable(monkeypatch)
    h = await _headers(make_user, login_as)
    r = await client.put("/api/admin/settings/updates", json={"api_url": _MIRROR}, headers=h)
    assert r.status_code == 200, r.text
    assert settings_svc.get(db, K.UPDATES_API_URL) == _MIRROR
    assert au.get_settings(db).enabled is False
    assert not _auto_update_rows(db)


@pytest.mark.asyncio
async def test_what_a_forged_source_announced_is_gone_once_the_url_is_put_back(
    client, db, make_user, login_as, monkeypatch
):
    """Installs are decided from the release cache, and a new URL left it in
    place. Without the password: point the URL at a forged source (automatic
    updates go off), check (its answer is cached with a fresh last_success_at),
    put the original URL back. Once an admin turned automatic updates on again
    with the password - the URL looked right - the task scheduled the forged
    release before the daily check replaced it."""
    _unresolvable(monkeypatch)
    _releases(monkeypatch, _FORGED)
    h = await _headers(make_user, login_as)
    _enable(db, scope="minor")
    assert (await client.put("/api/admin/settings/updates", json={"api_url": _MIRROR}, headers=h)).status_code == 200
    assert (await release_check.run_check(db, manual=True))["latest_version"] == "v2.20.0"
    original = {"api_url": release_check.DEFAULT_UPDATES_API_URL}
    assert (await client.put("/api/admin/settings/updates", json=original, headers=h)).status_code == 200

    r = await client.put("/api/admin/settings/auto-update", json={"enabled": True, "password": PASSWORD}, headers=h)
    assert r.status_code == 200, r.text
    assert au.schedule(db)["scheduled"] is False
    assert maintenance_svc.get_pending_update(db) is None
    cached = release_check.read_cached(db)
    assert (cached["latest_version"], cached["latest_published_at"], cached["last_success_at"]) == (None, None, None)


@pytest.mark.asyncio
async def test_a_check_still_running_when_the_url_is_put_back_installs_nothing(
    client, db, make_user, login_as, monkeypatch
):
    """Clearing the cache when the URL changes is not enough by itself: the
    forged source can hold its answer until the original URL is back (the fetch
    has a timeout per read, not in total), and the check then caches it after
    the clear, under the original URL."""
    _unresolvable(monkeypatch)
    h = await _headers(make_user, login_as)
    _enable(db, scope="minor")
    assert (await client.put("/api/admin/settings/updates", json={"api_url": _MIRROR}, headers=h)).status_code == 200

    async def answer_once_the_url_is_back(_url):
        original = {"api_url": release_check.DEFAULT_UPDATES_API_URL}
        assert (await client.put("/api/admin/settings/updates", json=original, headers=h)).status_code == 200
        return _FORGED

    monkeypatch.setattr(release_check, "_fetch_releases", answer_once_the_url_is_back)
    assert (await release_check.run_check(db, manual=True))["latest_version"] == "v2.20.0"
    r = await client.put("/api/admin/settings/auto-update", json={"enabled": True, "password": PASSWORD}, headers=h)
    assert r.status_code == 200, r.text
    assert au.schedule(db) == {"scheduled": False, "reason": "release_check_stale"}
    assert maintenance_svc.get_pending_update(db) is None


# --- config backup ------------------------------------------------------------------------


def test_config_backup_keeps_the_setting_but_not_the_runtime_state():
    from app.services import config_backup

    transient = config_backup._TRANSIENT_SETTING_KEYS
    assert {K.UPDATES_AUTO_SKIP_TAG, K.MAINTENANCE_HANDOFF_JOB, K.MAINTENANCE_ROLLBACK_JOB} <= transient
    assert (
        not {K.UPDATES_AUTO_ENABLED, K.UPDATES_AUTO_SCOPE, K.UPDATES_AUTO_MIN_AGE_HOURS, K.UPDATES_CHANNEL} & transient
    )


@pytest.mark.asyncio
async def test_a_channel_save_writes_off_the_event_loop(client, db, make_user, login_as, monkeypatch):
    """B7-12: an `async def` route ran its settings writes, audit insert and
    commit on the backend's one event loop; only the re-check belongs there."""
    import asyncio

    _releases(monkeypatch, _FULL_AND_PRE)
    h = await _headers(make_user, login_as)
    real = settings_svc.set_value
    on_loop: dict[str, bool] = {}

    def _spy(db, *, key, **kw):
        try:
            asyncio.get_running_loop()
            on_loop[key] = True
        except RuntimeError:
            on_loop[key] = False
        return real(db, key=key, **kw)

    monkeypatch.setattr(settings_svc, "set_value", _spy)
    r = await client.put("/api/admin/settings/auto-update", json={"channel": "testing"}, headers=h)
    assert r.status_code == 200, r.text
    assert on_loop[K.UPDATES_CHANNEL] is False
    assert on_loop[CacheKeys.LATEST_VERSION] is True, "control: the re-check still ran, on the loop"
