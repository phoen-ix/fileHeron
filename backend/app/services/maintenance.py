"""Maintenance mode (v1.34.0).

When enabled, NEW file transfers are refused with 503 `MAINTENANCE_MODE` while
in-progress ones are allowed to finish; the rest of the app stays usable. Toggled
manually by an admin or automatically by the postpone-update flow (a deferred
self-update stored in `maintenance.pending_update`, fired by the drain worker).

This is the kv + gate layer only; the live "is anything transferring right now"
counters live in `services/transfer_activity.py`, and the deferred-update
orchestration in `workers/drain_pending_update.py`.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType
from ..models.user import User
from ..utils.http_range import is_partial_continuation
from ..utils.timeutil import utc_now
from . import phrases
from . import settings as settings_svc
from .audit import record_audit_event

logger = logging.getLogger("fileheron.maintenance")


def is_enabled(db: Session) -> bool:
    return settings_svc.get_bool(db, settings_svc.Keys.MAINTENANCE_ENABLED, default=False)


def get_message(db: Session) -> str:
    return (settings_svc.get(db, settings_svc.Keys.MAINTENANCE_MESSAGE) or "").strip()


def set_enabled(
    db: Session,
    enabled: bool,
    *,
    actor: User | None,
    message: str | None = None,
    request=None,
    audit: bool = True,
) -> None:
    """Flip the flag (and optional banner message). Caller commits.

    A flip either way also drops the update hand-off stamp: it explains only the
    maintenance a hand-off turned on. Kept after an admin had switched that off
    by hand, it later let the drain lift maintenance the admin turned on for a
    restore or a storage move, unaudited. Editing the banner while an update
    runs flips nothing and keeps it."""
    if enabled != is_enabled(db):
        set_handoff_at(db, None, actor=actor)
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MAINTENANCE_ENABLED,
        value="true" if enabled else "false",
        actor=actor,
    )
    if message is not None:
        settings_svc.set_value(
            db,
            key=settings_svc.Keys.MAINTENANCE_MESSAGE,
            value=message.strip() or None,
            actor=actor,
        )
    if audit:
        record_audit_event(
            db,
            event_type=(AuditEventType.maintenance_enabled if enabled else AuditEventType.maintenance_disabled),
            actor_user_id=actor.id if actor else None,
            target_type="settings",
            target_id="maintenance",
            request=request,
        )


def refuse_if_maintenance(db: Session, *, request=None, kind: str = "transfer", file_id: str | None = None) -> None:
    """Raise 503 when maintenance mode blocks a NEW transfer.

    `kind="download"` lets a ranged continuation through - a resumed/ranged GET
    is finishing an in-progress download, not starting a new one, and the whole
    point of maintenance mode is to let in-progress transfers complete.

    That exemption used to be granted on the SHAPE of the header alone, so
    `Range: bytes=1-` on a brand-new connection walked straight past the gate -
    a one-header bypass of the control that pauses transfers before an update
    (audit 2026-07-30, config-7). It now also requires this instance to have
    actually started serving that file inside
    `transfer_activity.RECENT_DOWNLOAD_TTL_SEC`, which is what makes
    "continuation" a claim we can check rather than one we take on trust.

    The download BUDGET is corroborated too, and has been since v2.6.0 - but on
    DIFFERENT evidence, and the difference is load-bearing. This gate asks "did
    this instance serve bytes for this file recently", which is the right
    question for a drain and the wrong one for a budget: it is not keyed on who
    is asking, so under it one principal's activity corroborated another's. The
    budget asks "has THIS principal already PAID", via
    `transfer_activity.was_download_paid` on the anonymous paths and a recent
    `download_log` row on the authenticated ones.

    Do not "restore consistency" by pointing the budget back at this mark. This
    docstring used to claim the opposite - that leaving the budget uncorroborated
    was "a documented, accepted tradeoff", justified by a phone switching
    networks. Both halves were wrong: the tradeoff was closed in v2.6.0, and the
    network-switch reasoning never applied, because the mark is keyed on the
    file and has never looked at the client. It was corrected in the release
    notes, in CLAUDE.md and in the audit record, and this copy was missed - which
    left the only surviving statement of the retracted reasoning sitting in the
    first file anyone opens when working on this gate.
    """
    if not is_enabled(db):
        return
    # NO FILE ID, NO EXEMPTION. `file_id is None` used to RETURN - a caller that
    # passed a request but no file id got the exemption on the bare header. Any
    # new ranged surface written in the shape of the existing request-less call
    # sites would have honoured `Range: bytes=1-` as a continuation and started
    # a brand-new transfer mid-drain, and the unit test passed only through that
    # hole (audit #2).
    if (
        kind == "download"
        and request is not None
        and file_id is not None
        and is_partial_continuation(request)
        and _transfer_is_in_flight(file_id)
    ):
        return
    raise AppError(
        503,
        "MAINTENANCE_MODE",
        get_message(db) or "The server is in maintenance mode; new transfers are paused. Please try again shortly.",
    )


# --- deferred (postponed) update record -----------------------------------


def get_pending_update(db: Session) -> dict | None:
    raw = settings_svc.get(db, settings_svc.Keys.MAINTENANCE_PENDING_UPDATE)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        logger.warning("maintenance.pending_update unparseable; ignoring")
        return None


def set_pending_update(db: Session, record: dict | None, *, actor: User | None) -> None:
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MAINTENANCE_PENDING_UPDATE,
        value=json.dumps(record) if record is not None else None,
        actor=actor,
    )


def schedule_pending_update(
    db: Session,
    *,
    target_tag: str,
    backup: bool,
    requested_by: User | None,
    origin: str,
    request=None,
) -> str:
    """Defer an update until transfers drain: maintenance on, plus the pending
    record `drain_pending_update` fires once nothing is in flight or the wait
    runs out. Shared by the admin's "Postpone" and the automatic updater
    (`origin` "admin" / "auto"; `requested_by` None for the latter). Returns
    the deadline. Caller commits."""
    from datetime import timedelta

    from . import settings_registry

    wait_min = settings_registry.effective(db, settings_registry.K.UPDATES_DRAIN_MAX_WAIT_MIN)
    deadline = (utc_now() + timedelta(minutes=int(wait_min))).isoformat()
    set_enabled(db, True, actor=requested_by, request=request)
    set_pending_update(
        db,
        {
            "target_tag": target_tag,
            "deadline_iso": deadline,
            "requested_by_id": requested_by.id if requested_by else None,
            "backup": backup,
            "origin": origin,
        },
        actor=requested_by,
    )
    return deadline


def get_handoff_job(db: Session) -> dict | None:
    raw = settings_svc.get(db, settings_svc.Keys.MAINTENANCE_HANDOFF_JOB)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def set_handoff_job(db: Session, record: dict | None, *, actor: User | None = None) -> None:
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MAINTENANCE_HANDOFF_JOB,
        value=json.dumps(record) if record is not None else None,
        actor=actor,
    )


_TERMINAL_JOB_STATES = ("healthy", "failed", "rolled_back")


def report_handoff_outcome(db: Session) -> str | None:
    """Report how a handed-off update ended, once. Returns the job's terminal
    state when it reported one, else None.

    A postponed or automatic update runs with nobody watching the Update
    dialog, and the job file is overwritten by the next job - so a failure or
    an automatic rollback went unrecorded and unannounced, and
    `update_completed` / `update_failed` were declared but never written. The
    drain worker calls this every minute; it is one kv read when nothing was
    handed off. An automatic update that did not end healthy marks its tag so
    the automatic updater does not try it again (a manual Update still can).

    The direct Update registers its job here too (origin "direct", from
    `POST /system/update`). It did not: on the reference host the fortnight to
    2026-12-13 shows seven `update_triggered` rows and five `update_completed` -
    the two updates an admin started by hand have no outcome in the audit log,
    and one that failed after the tab was closed would have reached nobody.
    Somebody watching the dialog is not a record."""
    record = get_handoff_job(db)
    if record is None:
        return None
    from .release_apply import get_job

    job_id = str(record.get("job_id") or "")
    tag = str(record.get("target_tag") or "")
    origin = str(record.get("origin") or "admin")
    try:
        job = get_job(job_id)
    except AppError:
        # The job file has moved on (a newer job) or is gone: the outcome can no
        # longer be read, and keeping the record would retry this forever.
        logger.warning("handed-off update job %s is no longer readable; dropping its record", job_id)
        set_handoff_job(db, None)
        db.commit()
        return None
    state = job.get("state")
    if state not in _TERMINAL_JOB_STATES:
        return None
    healthy = state == "healthy"
    error = (job.get("error") or "")[:500] or None
    record_audit_event(
        db,
        event_type=AuditEventType.update_completed if healthy else AuditEventType.update_failed,
        actor_user_id=None,
        target_type="update_job",
        target_id=job_id,
        metadata={"target_tag": tag, "origin": origin, "state": state, "error": error},
    )
    if not healthy and origin == "auto":
        settings_svc.set_value(db, key=settings_svc.Keys.UPDATES_AUTO_SKIP_TAG, value=tag, actor=None)
    set_handoff_job(db, None)
    db.commit()
    try:
        from . import admin_alerts

        detail_key, detail_values = _outcome_detail(state, tag, origin)
        admin_alerts.notify_admins(
            db,
            link_url="/admin/system",
            payload=phrases.say(
                {
                    "reason": "update_completed" if healthy else "update_failed",
                    "target_tag": tag,
                    "via": origin,
                    "error": error,
                },
                "detail",
                detail_key,
                **detail_values,
            ),
        )
        db.commit()
    except Exception:
        logger.exception("update outcome: admin ops alert failed")
    logger.info("handed-off update %s to %s ended %s (origin=%s)", job_id, tag, state, origin)
    return state


def _outcome_detail(state: str, tag: str, origin: str) -> tuple[str, dict]:
    """The phrase (key, values) that tells an admin how a handed-off update
    ended, worded per reader (`services/phrases.py`)."""
    what = phrases.recipe(f"ops.detail.update_what.{origin if origin in ('auto', 'direct') else 'postponed'}")
    outcome = {"healthy": "update_done", "rolled_back": "update_rolled_back"}.get(state, "update_failed")
    if origin == "auto" and state != "healthy":
        outcome += "_auto"
    return f"ops.detail.{outcome}", {"what": what, "tag": tag}


def get_rollback_job(db: Session) -> dict | None:
    raw = settings_svc.get(db, settings_svc.Keys.MAINTENANCE_ROLLBACK_JOB)
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def set_rollback_job(db: Session, record: dict | None, *, actor: User | None = None) -> None:
    """Remember the job a Rollback launched ({job_id, target_tag}); the caller
    commits.

    A key of its OWN, not `maintenance.handoff_job`: a rollback is concluded by
    the worker of the release it returns to, and one from before this existed
    reads that key and would announce "the postponed update to <tag> finished"
    for it. A key it does not know it leaves alone."""
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MAINTENANCE_ROLLBACK_JOB,
        value=json.dumps(record) if record is not None else None,
        actor=actor,
    )


def report_rollback_outcome(db: Session) -> str | None:
    """Report how a Rollback ended, once. Returns the job's terminal state when
    it reported one, else None.

    `rollback_completed` and `rollback_failed` were declared and never written:
    a rollback left `rollback_triggered` in the audit log and nothing after it,
    and one that failed once the admin had closed the dialog reached nobody.
    Called by the drain worker beside `report_handoff_outcome`; one kv read when
    no rollback is on record."""
    record = get_rollback_job(db)
    if record is None:
        return None
    from .release_apply import get_job

    job_id = str(record.get("job_id") or "")
    tag = str(record.get("target_tag") or "")
    try:
        job = get_job(job_id)
    except AppError:
        logger.warning("rollback job %s is no longer readable; dropping its record", job_id)
        set_rollback_job(db, None)
        db.commit()
        return None
    state = job.get("state")
    if state not in _TERMINAL_JOB_STATES:
        return None
    healthy = state == "healthy"
    error = (job.get("error") or "")[:500] or None
    record_audit_event(
        db,
        event_type=AuditEventType.rollback_completed if healthy else AuditEventType.rollback_failed,
        actor_user_id=None,
        target_type="update_job",
        target_id=job_id,
        metadata={"target_tag": tag, "state": state, "error": error},
    )
    set_rollback_job(db, None)
    db.commit()
    try:
        from . import admin_alerts

        admin_alerts.notify_admins(
            db,
            link_url="/admin/system",
            payload=phrases.say(
                {
                    "reason": "rollback_completed" if healthy else "rollback_failed",
                    "target_tag": tag,
                    "error": error,
                },
                "detail",
                "ops.detail.rollback_done" if healthy else "ops.detail.rollback_failed",
                tag=tag,
            ),
        )
        db.commit()
    except Exception:
        logger.exception("rollback outcome: admin ops alert failed")
    logger.info("rollback %s to %s ended %s", job_id, tag, state)
    return state


# How long a handed-off update may leave the gate shut before the drain worker
# decides no new container is coming and lifts it. Generously above a normal
# pull+restart; the failure it bounds is "the executor died", not "the pull is
# slow".
HANDOFF_STALE_MIN = 30


def set_handoff_at(db: Session, value: str | None, *, actor: User | None = None) -> None:
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.MAINTENANCE_UPDATE_HANDOFF_AT,
        value=value,
        actor=actor,
    )


def get_handoff_at(db: Session) -> str | None:
    return settings_svc.get(db, settings_svc.Keys.MAINTENANCE_UPDATE_HANDOFF_AT)


# How long an update hand-off stamp can explain the maintenance flag. Past this
# the update it belonged to is over, one way or another.
_HANDOFF_MAX_AGE_SEC = 6 * 3600


def _transfer_is_in_flight(file_id: str) -> bool:
    from . import transfer_activity

    return transfer_activity.was_download_recent(file_id)


def handoff_age_sec(stamp: str | None) -> float | None:
    """Seconds since a hand-off stamp, or None when it cannot be parsed.

    The one parse for both readers: the drain worker had its own copy without
    the tz normalisation below, so an aware stamp raised TypeError in the
    worker while this one accepted it (audit 2026-11-08)."""
    from datetime import datetime

    try:
        when = datetime.fromisoformat(stamp or "")
    except TypeError, ValueError:
        return None
    if when.tzinfo is not None:
        from ..utils.timeutil import to_naive_utc

        when = to_naive_utc(when)
    return (utc_now() - when).total_seconds()


def _handoff_is_stale(stamp: str) -> bool:
    age = handoff_age_sec(stamp)
    return age is None or age > _HANDOFF_MAX_AGE_SEC


def fail_unclaimed_handoff(db: Session) -> bool:
    """Fail a handed-off job the updater has not even claimed HANDOFF_STALE_MIN
    after the hand-off. Returns whether it did.

    The shim claims a job within seconds, so one still `pending` then means no
    shim is running, and `pending` counts as in flight: nothing lifted the gate,
    nothing reported, and past the 6 h stamp bound not even a restart lifted it.
    Failed in the job file, it is reported like any failed update and the gate
    lifts, a shim started later does not run it unannounced, and Update is no
    longer refused as in progress."""
    record = get_handoff_job(db)
    age = handoff_age_sec(get_handoff_at(db))
    if record is None or age is None or age < HANDOFF_STALE_MIN * 60:
        return False
    from .release_apply import fail_if_unclaimed

    error = (
        f"the updater did not pick this job up within {HANDOFF_STALE_MIN} min - is the "
        "updater-shim container running? Nothing was changed."
    )
    if not fail_if_unclaimed(str(record.get("job_id") or ""), error):
        return False
    logger.warning("handed-off update job %s was never claimed; marked failed", record.get("job_id"))
    return True


def clear_maintenance_after_update(db: Session) -> bool:
    """Lift maintenance once an update hand-off has concluded.

    Called from the backend's boot (the new container IS the conclusion) and
    from the drain worker (which covers the hand-off that never produced one).
    No-op unless maintenance is on with nothing pending. Returns whether it
    lifted anything."""
    if not is_enabled(db):
        return False
    if get_pending_update(db) is not None:
        return False
    handoff = get_handoff_at(db)
    if handoff is None:
        # Maintenance an operator turned on by hand: not ours to lift.
        return False
    # A STALE stamp is not ours either. The stamp is written at hand-off and
    # cleared when the new container boots; a hand-off that never produced one
    # leaves it behind indefinitely. An operator who later turned maintenance on
    # by hand - to run a storage migration or a DB restore - had it lifted
    # inside 60 seconds by the drain worker, on the strength of a stamp from
    # weeks earlier, with no audit row explaining why (audit #2).
    if _handoff_is_stale(handoff):
        logger.warning(
            "maintenance: ignoring an update hand-off stamp from %s - too old to "
            "be about the maintenance currently enabled; clearing it and leaving "
            "maintenance on",
            handoff,
        )
        set_handoff_at(db, None, actor=None)
        db.commit()
        return False
    set_enabled(db, False, actor=None, audit=False)
    set_handoff_at(db, None, actor=None)
    db.commit()
    logger.info("maintenance lifted after update hand-off")
    return True


def apply_pending_update(
    db: Session,
    *,
    actor: User | None = None,
    request=None,
    reason: str = "drain",
    backup: bool | None = None,
) -> dict | None:
    """Fire the deferred update: clear the pending record, keep maintenance ON,
    and hand the tag to the updater. Used by the drain worker and the admin
    'update now' control. Returns the job dict, or None if nothing is pending.

    **Maintenance is deliberately NOT lifted here.** It used to be, on the
    reasoning that a container replaced mid-call must not come back stuck in
    maintenance - but that opened the gate for the whole image-pull window, the
    one stretch where a new upload is most likely to be interrupted by the
    restart it just raced. The property is preserved from the other end
    instead: the new container clears maintenance on boot when nothing is
    pending (see main.py's lifespan), and the drain worker lifts it if the
    hand-off produces no new container within the stale window
    (audit 2026-07-30, flow-maintenance-5).

    On a hand-off FAILURE the pending record is restored so the next drain tick
    retries. That was not a rare path - the drain worker runs in the worker
    container, which had no /state bind mount, so this call failed EVERY time
    (audit 2026-07-30). The mount is fixed in docker-compose.yml.

    `backup`: the "Update now" dialog's choice; otherwise the one stored when the
    update was postponed; otherwise (a record from before the checkbox) the
    admin default.
    """
    pending = get_pending_update(db)
    if not pending:
        return None
    from .release_check import RELEASE_TAG_RE

    tag = pending.get("target_tag")
    if not isinstance(tag, str) or not RELEASE_TAG_RE.fullmatch(tag):
        # The release-tag shape is enforced by a Pydantic validator on the admin
        # route, and this entry point never goes through it: the tag comes back
        # out of a kv row and straight into `docker pull ...:<tag>` on the host.
        # Anything that can write app_settings could otherwise pin the whole
        # deployment to a tag of its choosing, with no password re-auth. Drop the
        # record rather than hand it on, and rather than retry a value that will
        # never become valid once a minute forever.
        logger.error("pending update has an invalid target_tag=%r; discarding", tag)
        set_pending_update(db, None, actor=actor)
        # Nothing is going to happen, so the gate must not stay shut.
        set_enabled(db, False, actor=actor, audit=False)
        set_handoff_at(db, None, actor=actor)
        db.commit()
        return None
    set_pending_update(db, None, actor=actor)
    set_handoff_at(db, utc_now().isoformat(), actor=actor)
    db.commit()

    from .release_apply import apply as _release_apply
    from .release_apply import job_options

    if backup is None:
        stored = pending.get("backup")
        if isinstance(stored, bool):
            backup = stored
        else:
            from . import settings_registry

            backup = bool(settings_registry.effective(db, settings_registry.K.UPDATES_BACKUP_DEFAULT))
    options = job_options(db, backup=backup)
    try:
        result = _release_apply(action="update", target_tag=pending["target_tag"], options=options)
    except Exception:
        db.rollback()
        set_enabled(db, True, actor=actor, audit=False)
        set_pending_update(db, pending, actor=actor)
        set_handoff_at(db, None, actor=actor)
        db.commit()
        logger.exception(
            "pending update hand-off failed for tag=%s; restored maintenance + "
            "pending record so the next drain tick retries",
            pending["target_tag"],
        )
        raise
    origin = pending.get("origin") if pending.get("origin") in ("admin", "auto") else "admin"
    # Nobody is watching this job: remember it so report_handoff_outcome can
    # announce how it ended.
    set_handoff_job(
        db,
        {"job_id": result["job_id"], "target_tag": pending["target_tag"], "origin": origin},
        actor=actor,
    )
    record_audit_event(
        db,
        event_type=AuditEventType.update_triggered,
        actor_user_id=actor.id if actor else None,
        target_type="update_job",
        target_id=result["job_id"],
        metadata={"target_tag": pending["target_tag"], "via": reason, "backup": backup, "origin": origin},
        request=request,
    )
    db.commit()
    # The direct /system/update path fans an ops alert out to every admin; the
    # postponed path did not, so the update an admin scheduled and walked away
    # from restarted the stack with nobody told. Same event, same audience,
    # regardless of which path fired it (audit 2026-07-30). Best-effort: a
    # notification failure must not unwind an update that has already been
    # handed to the executor.
    try:
        # The same ops_alert the direct /system/update route sends, so an admin
        # sees one consistent event whichever way the update was triggered.
        from . import admin_alerts

        admin_alerts.notify_admins(
            db,
            payload={"reason": "update_triggered", "target_tag": pending["target_tag"], "via": reason},
            link_url="/admin/system",
        )
        # `dispatch` is caller-commits: it writes the in-app Notification row
        # and the queued mail_log row, and defers the SSE publish and the
        # send-email job to `run_after_commit`. Neither caller commits after
        # this - the drain worker closes its session (a rollback) and the admin
        # route just returns - so every row was discarded and the deferred job
        # never enqueued. The alert this block exists to send reached nobody.
        db.commit()
    except Exception:
        logger.exception("pending update: admin ops alert failed (update proceeds)")
    logger.info("pending update applied: tag=%s via=%s", pending["target_tag"], reason)
    return result


def cancel_pending_update(db: Session, *, actor: User | None, request=None) -> bool:
    """Cancel a postponed update and leave maintenance mode. Returns True if there
    was something to cancel."""
    had_pending = get_pending_update(db) is not None
    if not had_pending:
        # Nothing to cancel - and crucially, do NOT touch the maintenance flag.
        # This used to disable maintenance unconditionally, so an admin who had
        # enabled it by hand to run a database operation could have it silently
        # lifted by a colleague clicking Cancel on an update banner that was
        # already gone. Cancel only undoes what postpone did (audit 2026-07-30).
        return False
    set_pending_update(db, None, actor=actor)
    set_enabled(db, False, actor=actor)
    record_audit_event(
        db,
        event_type=AuditEventType.update_postpone_cancelled,
        actor_user_id=actor.id if actor else None,
        target_type="update_job",
        target_id=None,
        request=request,
    )
    db.commit()
    return had_pending
