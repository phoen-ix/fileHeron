"""/api/admin/system - operator-facing health + cron history.

Closes the "no admin observability" gap from the operational audit.
Surfaces:

- Live liveness of DB / Redis / AV (same probes /api/health does, but
  scoped to the admin shell so unauth callers don't see internals).
- Last N runs per registered cron, with duration + status + result.
- Recent cron failures across all crons (for the "what blew up
  overnight?" view).
- Count of email_undeliverable audit events in the last 24h (the
  signal that ops_check picks up to alert admins).

Read-only. No mutating endpoints - the cron_tracker writes the rows.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from ...config import settings
from ...dependencies import get_current_admin, get_db
from ...middleware.errors import AppError
from ...models.audit_log import AuditEventType, AuditLog
from ...models.cron_run import CronRun, CronRunStatus
from ...models.user import User, UserRole
from ...redis_client import get_redis
from ...schemas.system import (
    BackupStatus,
    CancelPendingUpdateResponse,
    CheckUpdatesResult,
    CronRunListResponse,
    EnvCopyConfirmRequest,
    LiveChecksResponse,
    RunCronNowResponse,
    SystemStatusResponse,
    TransferActivityResponse,
    UpdateApplyResult,
    UpdaterJob,
    UpdaterStatus,
)
from ...services import admin_alerts, cron_schedule, cron_tracker
from ...services import backup_status as backup_status_svc
from ...services import email as email_svc
from ...utils.timeutil import utc_now

logger = logging.getLogger("fileheron.admin.system")

router = APIRouter()

# The SSE stream lives on its own router because it CANNOT sit behind the
# global `_gate`: that gate calls get_actor, which requires an Authorization
# header, and EventSource cannot send one - which is the entire reason this
# endpoint accepts a signed `?token=` instead. Mounted ungated in main.py,
# exactly as notifications.stream_router is. Until 2026-08-15 it was inside the
# gate, so the admin system page's stream answered 401 AUTH_REQUIRED before
# reaching this handler and had never once connected.
stream_router = APIRouter()

# Allowlist for the on-demand run endpoint = the cron schedule registry (single
# source of truth, v1.28.0). Each is in WorkerSettings.functions (enqueueable by
# name) and idempotent.
_KNOWN_CRONS = list(cron_schedule.REGISTRY)


def _live_checks() -> dict:
    """Mirror /api/health's probes - DB, Redis, AV - plus the background
    worker's heartbeat. Probes run fresh on every call; `checked_at` records
    when, so the UI can show 'checked <time>'.

    A failed probe answers only the exception's class name; its message (a
    host, a port, a path) goes to the server log (CodeQL
    py/stack-trace-exposure, owner decision 2026-11-11)."""
    out: dict = {"checked_at": utc_now().isoformat()}

    # DB - if we got this far the request session worked, so just label OK.
    out["db"] = {"status": "ok", "error_type": None}

    try:
        get_redis().ping()
        out["redis"] = {"status": "ok", "error_type": None}
    except Exception as e:
        logger.warning("live check: redis ping failed", exc_info=True)
        out["redis"] = {"status": "down", "error_type": type(e).__name__}

    if getattr(settings, "AV_SKIP", False):
        out["av"] = {"status": "skipped", "error_type": None}
    else:
        try:
            from ...services import av_scan

            out["av"] = {"status": "ok" if av_scan.ping() else "down", "error_type": None}
        except Exception as e:
            logger.warning("live check: clamav ping failed", exc_info=True)
            out["av"] = {"status": "down", "error_type": type(e).__name__}

    # Not a probe of its own: the worker's heartbeat, read. It is the one check
    # here that the worker cannot report for itself - every alarm runs inside it.
    from ...services import worker_liveness

    out["worker"] = worker_liveness.read()

    return out


def _cron_row_dict(row: CronRun | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id,
        "job_name": row.job_name,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "status": row.status.value if isinstance(row.status, CronRunStatus) else row.status,
        "duration_ms": row.duration_ms,
        "result_summary": row.result_summary,
        "error_msg": row.error_msg,
    }


@router.get("/system/status", response_model=SystemStatusResponse)
def system_status(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> dict:
    """One-shot view for the admin /admin/system page."""
    # Two queries for every task, whatever the size of the registry - this loop
    # used to run a latest-row and a 24h-count query per task.
    newest_runs = cron_tracker.latest_runs(db)
    counts = cron_tracker.run_counts_since(db, utc_now() - timedelta(hours=24))
    crons = [
        {
            "job_name": name,
            "last_run": _cron_row_dict(newest_runs.get(name)),
            "last_24h": {status: counts.get(name, {}).get(status, 0) for status in ("success", "failure", "running")},
        }
        for name in _KNOWN_CRONS
    ]

    recent_failures = [
        _cron_row_dict(r)
        for r in (
            db.query(CronRun)
            .filter(CronRun.status == CronRunStatus.failure)
            .order_by(CronRun.started_at.desc(), CronRun.id.desc())
            .limit(10)
            .all()
        )
    ]

    cutoff_24h = utc_now() - timedelta(hours=24)
    email_undeliverable_24h = (
        db.query(AuditLog)
        .filter(
            AuditLog.event_type == AuditEventType.email_undeliverable.value,
            AuditLog.created_at >= cutoff_24h,
        )
        .count()
    )

    from ...services import release_check as release_check_svc
    from ...version import GIT_SHA, VERSION

    cached = release_check_svc.read_cached(db)
    latest = cached.get("latest_version")
    update_available = release_check_svc.is_newer(latest, VERSION)

    return {
        "live": _live_checks(),
        "crons": crons,
        "recent_failures": recent_failures,
        "email_undeliverable_24h": email_undeliverable_24h,
        "version": {
            "running": VERSION,
            "sha": GIT_SHA,
            "running_release_url": release_check_svc.html_release_url_for_tag(db, VERSION),
            "latest": latest,
            "update_available": update_available,
            "last_check_at": cached.get("last_check_at"),
            "last_success_at": cached.get("last_success_at"),
            "last_check_error": cached.get("last_check_error"),
            "release_notes": cached.get("latest_body"),
            "release_url": cached.get("latest_url"),
            "release_published_at": cached.get("latest_published_at"),
            "latest_prerelease": cached["latest_prerelease"],
        },
        "backup": backup_status_svc.status(db),
        # Outside production an unsent mail is printed to the log: the dev flow.
        "sends_mail": email_svc.resolve_smtp_config(db).is_configured or not settings.is_production,
    }


@router.put("/system/env-copy-confirmed", response_model=BackupStatus)
def confirm_env_copy(
    payload: EnvCopyConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """An admin states that a copy of `.env` is kept apart from the backups, or
    takes that back. It ends the reminder on the status page; nothing checks
    the statement - the file is on the host, out of this process's reach."""
    from ...services.audit import record_audit_event

    backup_status_svc.set_env_copy_confirmed(db, confirmed=payload.confirmed, actor=admin)
    record_audit_event(
        db,
        event_type=AuditEventType.settings_changed,
        actor_user_id=admin.id,
        target_type="settings",
        target_id="backup_copy",
        metadata={"confirmed": payload.confirmed},
        request=request,
    )
    db.commit()
    return backup_status_svc.status(db)


@stream_router.get("/system/stream")
async def system_stream(
    request: Request,
    db: Session = Depends(get_db),
    token: str | None = None,
    authorization: str | None = Header(default=None),
) -> StreamingResponse:
    """Long-lived SSE for the /admin/system page. Reuses the existing
    `sse_token` minted at /api/notifications/stream-token (browser
    can't send Authorization headers from EventSource) and checks the
    bearer is admin server-side. Per-stream auth, no per-event auth.
    The caller is resolved exactly as the notifications stream resolves it
    (`sse_token.resolve_stream_user`: revocation, disabled accounts, the
    mandatory-2FA gate); only the role check is this route's own.
    """
    from ...services import sse as sse_svc
    from ...services import sse_token as sse_token_svc

    user = sse_token_svc.resolve_stream_user(request, db, token=token, authorization=authorization)
    if user.role != UserRole.admin:
        raise AppError(403, "FORBIDDEN", "Admin role required.")

    # The stream does no DB work after this point, so release the pooled connection
    # now instead of pinning it for the whole ~60s life of the response. A handful of
    # open /admin/system tabs would otherwise hold a real slice of a 10+20 pool and
    # every other request would queue behind them until DB_POOL_TIMEOUT_SEC. get_db's
    # teardown close() then becomes a no-op. Mirrors routers/notifications.py::stream.
    db.close()

    # Same per-user cap the notification stream carries, on its own budget:
    # this route was the one long-lived connection an admin could open without
    # limit, each holding a Redis pubsub subscription for 60s.
    if not sse_svc.try_acquire_admin_stream(user.id):
        raise AppError(429, "TOO_MANY_STREAMS", "Too many concurrent connections; close some tabs.")

    admin_id = user.id

    async def _capped_stream():
        try:
            async for frame in sse_svc.stream_admin_events():
                yield frame
        finally:
            sse_svc.release_admin_stream(admin_id)

    return StreamingResponse(
        _capped_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.post("/system/check-updates", response_model=CheckUpdatesResult)
async def check_updates_now(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> dict:
    """Admin-triggered release check. Bypasses both the manual-mode guard
    and the 24h cadence - fires a real HTTP call and writes the cache.
    Returns the same shape as the cron's result so the SPA can toast
    'found vX.Y.Z' / 'up to date' / error."""
    from ...services import release_check as release_check_svc

    return await release_check_svc.run_check(db, manual=True)


@router.get("/system/cron-runs", response_model=CronRunListResponse)
def cron_runs(
    job_name: str | None = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> dict:
    """Paginated cron-runs feed for digging into a specific job's history."""
    q = db.query(CronRun)
    if job_name:
        q = q.filter(CronRun.job_name == job_name)
    rows = q.order_by(CronRun.started_at.desc(), CronRun.id.desc()).limit(limit).all()
    return {"items": [_cron_row_dict(r) for r in rows], "limit": limit}


@router.get("/system/live", response_model=LiveChecksResponse)
def live_checks_now(
    _admin: User = Depends(get_current_admin),
) -> dict:
    """On-demand re-run of the liveness probes (DB / Redis / AV). Lightweight
    sibling of /system/status that skips the cron + version queries - backs
    the 'Re-run' button on the Live checks card."""
    return {"live": _live_checks()}


@router.post("/system/crons/{job_name}/run", response_model=RunCronNowResponse)
async def run_cron_now(
    job_name: str,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Enqueue a scheduled cron to run immediately on the worker. The job's
    own @track_cron wrapper writes the CronRun row + publishes the SSE
    'cron_run' event, so the status table updates like any scheduled run.

    Restricted to the known-cron allowlist so arbitrary worker functions
    (which may require arguments) can't be enqueued through here."""
    if job_name not in _KNOWN_CRONS:
        raise AppError(404, "CRON_UNKNOWN", f"Unknown cron job '{job_name}'.")

    from ...services import job_queue
    from ...services.audit import record_audit_event

    await job_queue.aenqueue(job_name)
    record_audit_event(
        db,
        event_type=AuditEventType.cron_run_triggered,
        actor_user_id=admin.id,
        target_type="cron",
        target_id=job_name,
        metadata={"reason": "admin_on_demand"},
        request=request,
    )
    db.commit()
    return {"job_name": job_name, "queued": True}


# ---------------------------------------------------------------------------
# Self-update endpoints (v1.0.0 architecture). Backend writes update
# requests to /state/current_job.json; the shim container polls that
# file and spawns the executor. Trust is filesystem-membership in the
# compose project; no HMAC/HTTP between backend and shim. The user-
# facing chain (admin auth + password re-prompt + audit + notify-all-
# admins) stays at this boundary, unchanged.
# ---------------------------------------------------------------------------


class UpdateApplyRequest(BaseModel):
    # Same password the admin used to log in. Required to defend against
    # session-hijack abuse of a destructive-by-design action.
    password: str = Field(..., min_length=1, max_length=512)
    # Tag to apply. Updates only; rollback ignores this and reads the
    # stored rollback_target from the updater's state file.
    target_tag: str | None = Field(default=None, max_length=64)
    # When true, don't apply immediately: enter maintenance mode and let the
    # drain worker apply once in-flight transfers finish (or the max-wait cap
    # elapses). The SPA sets this after seeing active transfers.
    postpone: bool = Field(default=False)
    # Back up the database (+ Redis) before updating. None = the admin setting
    # `updates.backup_default`, so a client that predates the checkbox keeps
    # working. Rollback ignores it.
    backup: bool | None = Field(default=None)

    @field_validator("target_tag")
    @classmethod
    def _validate_target_tag(cls, v: str | None) -> str | None:
        # The tag flows into `docker pull ghcr.io/.../*:<tag>` and the FH_TAG
        # env on the host, so constrain it to the exact release-tag shape - no
        # shell metacharacters, no `latest`, no arbitrary ref (audit L22/L25).
        # The pattern is release_check's own constant: while the two were
        # written separately, release-check surfaced suffixed tags this
        # rejected, so the update banner offered a version whose button 422'd
        # (audit 2026-07-30).
        if v is None:
            return v
        from ...services.release_check import RELEASE_TAG_RE

        if not RELEASE_TAG_RE.fullmatch(v):
            raise ValueError("target_tag must be a release tag like v1.2.3")
        return v


def _verify_password_or_403(db: Session, user: User, password: str, *, request: Request) -> None:
    """Thin alias for services/step_up.verify_password_or_403.

    The rule moved to a service so the config-backup and erasure routes could
    apply it too - they are equally irreversible and had no re-auth at all,
    which made this gate look like a quirk of the updater rather than the policy
    it is."""
    from ...services.step_up import verify_password_or_403

    verify_password_or_403(db, user, password, request=request)


def _refuse_downgrade(target_tag: str) -> None:
    """An UPDATE only ever moves forward.

    The executor's update path does not stamp alembic, so an "update" to an
    older tag across a migration boots an image that cannot find the schema's
    revision - and without one it silently reinstalls old code. Going back is
    what Rollback is for: it records and restores the schema pointer. The
    banner that used to offer a downgrade is fixed in release_check.is_newer;
    this is the endpoint-side floor for a stale page or a hand-made request.
    A re-apply of the running version stays allowed (a deliberate redeploy)."""
    from ...services.release_check import version_key
    from ...version import VERSION

    running, target = version_key(VERSION), version_key(target_tag)
    if running is not None and target is not None and target < running:
        raise AppError(
            409,
            "DOWNGRADE_REFUSED",
            f"{target_tag} is older than the running {VERSION}; use Rollback to go back.",
        )


def _rollback_target(status: dict) -> str | None:
    """The recorded rollback target, or None when it names the running version.

    An update that rolled itself back left the public record naming the version
    it restored (older executors wrote it before the health check); the shim
    refuses that rollback, and its advice - delete the private record - loses
    the binding until the next healthy update."""
    from ...version import VERSION

    target = status.get("rollback_target")
    return None if target == VERSION else target


@router.get("/system/update-status", response_model=UpdaterStatus)
def update_status(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)) -> dict:
    """Read-only: what's the updater's current state? Returns
    {current_tag, rollback_target, job_in_progress} plus the two backup
    settings the Update dialog renders its checkbox from. Frontend polls
    this on mount + after kicking off a job."""
    from ...services import release_apply, settings_registry

    status = release_apply.get_version()
    status["rollback_target"] = _rollback_target(status)
    status["backup_default"] = bool(settings_registry.effective(db, settings_registry.K.UPDATES_BACKUP_DEFAULT))
    status["backup_on_db_change"] = bool(
        settings_registry.effective(db, settings_registry.K.UPDATES_BACKUP_ON_DB_CHANGE)
    )
    from ...services import auto_update as auto_update_svc
    from ...services import cron_schedule

    auto = auto_update_svc.get_settings(db)
    cron = cron_schedule.effective(db, auto_update_svc.CRON_NAME)
    status["auto_update"] = {
        "enabled": auto.enabled,
        "scope": auto.scope,
        "min_age_hours": auto.min_age_hours,
        "channel": auto.channel,
        "schedule_enabled": cron.enabled,
        "schedule_kind": cron.kind,
        "daily_time": cron.daily_time,
        "interval_minutes": cron.interval_minutes,
        "skipped_tag": auto_update_svc.skipped_tag(db),
    }
    return status


def _resolve_backup(db: Session, requested: bool | None) -> bool:
    """The dialog's choice, or the admin default when the caller sent none."""
    if requested is not None:
        return requested
    from ...services import settings_registry

    return bool(settings_registry.effective(db, settings_registry.K.UPDATES_BACKUP_DEFAULT))


@router.get("/system/update-jobs/{job_id}", response_model=UpdaterJob)
def update_job(job_id: str, _admin: User = Depends(get_current_admin)) -> dict:
    """Poll a specific job. The SPA hits this on a short interval while
    `state` is one of {queued, pulling, restarting}."""
    from ...services import release_apply

    return release_apply.get_job(job_id)


@router.post("/system/update", response_model=UpdateApplyResult)
def apply_update(
    payload: UpdateApplyRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Kick off an update to `target_tag`. Returns {job_id} immediately;
    the SPA polls /system/update-jobs/{job_id} for state."""
    from ...services import release_apply
    from ...services.audit import record_audit_event

    _verify_password_or_403(db, admin, payload.password, request=request)
    if not payload.target_tag:
        raise AppError(400, "INVALID_INPUT", "target_tag is required.")
    _refuse_downgrade(payload.target_tag)
    backup = _resolve_backup(db, payload.backup)

    if payload.postpone:
        from ...services import maintenance as maintenance_svc

        deadline = maintenance_svc.schedule_pending_update(
            db,
            target_tag=payload.target_tag,
            backup=backup,
            requested_by=admin,
            origin="admin",
            request=request,
        )
        record_audit_event(
            db,
            event_type=AuditEventType.update_postponed,
            actor_user_id=admin.id,
            target_type="update_job",
            target_id=None,
            metadata={"target_tag": payload.target_tag, "deadline": deadline, "backup": backup},
            request=request,
        )
        db.commit()
        return {
            "postponed": True,
            "target_tag": payload.target_tag,
            "deadline_iso": deadline,
        }

    # A direct (non-postponed) update must not leave an earlier POSTPONED record
    # behind: drain_pending_update would otherwise re-fire it and the box could
    # boot stuck in maintenance mode. Clear both idempotently (no-op when none).
    from ...services import maintenance as maintenance_svc

    if maintenance_svc.get_pending_update(db) is not None:
        maintenance_svc.set_pending_update(db, None, actor=admin)
        maintenance_svc.set_enabled(db, False, actor=admin, request=request)
        db.commit()

    result = release_apply.apply(
        action="update",
        target_tag=payload.target_tag,
        options=release_apply.job_options(db, backup=backup),
    )
    # The drain worker reports how the job ended (maintenance.report_handoff_outcome).
    # Only postponed and automatic updates were registered for that, so this one
    # left `update_triggered` in the audit log and never an outcome.
    maintenance_svc.set_handoff_job(
        db,
        {"job_id": result["job_id"], "target_tag": payload.target_tag, "origin": "direct"},
        actor=admin,
    )

    record_audit_event(
        db,
        event_type=AuditEventType.update_triggered,
        actor_user_id=admin.id,
        target_type="update_job",
        target_id=result["job_id"],
        metadata={"target_tag": payload.target_tag, "backup": backup},
        request=request,
    )
    admin_alerts.notify_admins(
        db,
        payload={
            "reason": "update_triggered",
            "actor_id": admin.id,
            "actor": admin.display_name or admin.email,
            "target_tag": payload.target_tag,
            "job_id": result["job_id"],
        },
        link_url="/admin/system",
    )
    db.commit()
    return result


@router.post("/system/rollback", response_model=UpdateApplyResult)
def apply_rollback(
    payload: UpdateApplyRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Roll back to the previously-running tag. Target is read from the
    updater's state file - caller doesn't pass it."""
    from ...services import release_apply
    from ...services.audit import record_audit_event

    _verify_password_or_403(db, admin, payload.password, request=request)
    if _rollback_target(release_apply.get_version()) is None:
        raise AppError(409, "NO_ROLLBACK_TARGET", "No previous version to roll back to.")
    release_apply.assert_rollback_can_read_files(db)
    result = release_apply.apply(action="rollback", target_tag=None)
    from ...services import maintenance as maintenance_svc

    maintenance_svc.set_rollback_job(
        db,
        {"job_id": result["job_id"], "target_tag": result.get("target_tag")},
        actor=admin,
    )

    record_audit_event(
        db,
        event_type=AuditEventType.rollback_triggered,
        actor_user_id=admin.id,
        target_type="update_job",
        target_id=result["job_id"],
        metadata={"target_tag": result.get("target_tag")},
        request=request,
    )
    admin_alerts.notify_admins(
        db,
        payload={
            "reason": "rollback_triggered",
            "actor_id": admin.id,
            "actor": admin.display_name or admin.email,
            "target_tag": result.get("target_tag"),
            "job_id": result["job_id"],
        },
        link_url="/admin/system",
    )
    db.commit()
    return result


@router.get("/system/transfer-activity", response_model=TransferActivityResponse)
def transfer_activity(db: Session = Depends(get_db), _admin: User = Depends(get_current_admin)) -> dict:
    """Live in-flight uploads/downloads + any postponed-update record. Drives the
    Update dialog ('N transfers in progress') and the postponed banner."""
    from ...services import maintenance as maintenance_svc
    from ...services import transfer_activity as ta

    snap = ta.snapshot(db)
    snap["maintenance_enabled"] = maintenance_svc.is_enabled(db)
    snap["pending_update"] = maintenance_svc.get_pending_update(db)
    return snap


@router.post("/system/update/now", response_model=UpdateApplyResult)
def force_pending_update(
    payload: UpdateApplyRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Apply a postponed update immediately, without waiting for transfers to
    drain. Password re-auth, same as the initial Update."""
    from ...services import maintenance as maintenance_svc

    _verify_password_or_403(db, admin, payload.password, request=request)
    result = maintenance_svc.apply_pending_update(
        db, actor=admin, request=request, reason="admin_force", backup=payload.backup
    )
    if result is None:
        raise AppError(409, "NO_PENDING_UPDATE", "There is no postponed update to apply.")
    return result


@router.post("/system/update/cancel", response_model=CancelPendingUpdateResponse)
def cancel_pending_update(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Cancel a postponed update and leave maintenance mode."""
    from ...services import maintenance as maintenance_svc

    cancelled = maintenance_svc.cancel_pending_update(db, actor=admin, request=request)
    return {"cancelled": cancelled}
