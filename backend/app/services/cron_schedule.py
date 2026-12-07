"""Admin-tunable cron schedules (v1.28.0).

Every background job's cadence is admin-editable: run every N minutes, or daily at
a fixed time (site timezone), or disabled. A single minute-dispatcher
(``workers/cron_dispatch.py``) reads this registry + the per-cron ``cron.<name>.*``
settings and enqueues jobs that are due. Defaults reproduce the historical fixed
ARQ schedule, so an upgrade is behaviour-neutral until an admin edits something.

This registry is also the allowlist for the on-demand "Run now" action (it replaced
the old ``_KNOWN_CRONS`` list).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from ..utils.timeutil import utc_now
from . import settings as settings_svc

KIND_INTERVAL = "interval"
KIND_DAILY = "daily"
_KINDS = (KIND_INTERVAL, KIND_DAILY)

_MAX_INTERVAL_MIN = 1440 * 7  # a week
_DEFAULT_DAILY = "02:00"

# On the testing channel the release check runs at least hourly, whatever its
# schedule says (a disabled one stays off). A testing host is the soak a
# promotion waits for, and its daily check left a fresh pre-release unseen there
# for up to a day (audit B7-16).
RELEASE_CHECK = "release_check"
TESTING_RELEASE_CHECK_MAX_MIN = 60


@dataclass(frozen=True)
class CronSpec:
    name: str
    group: str
    description: str
    default_kind: str
    default_interval_min: int = 60
    default_daily_time: str = _DEFAULT_DAILY
    min_interval_min: int = 1


# Order here is the display order. Defaults mirror the previous worker.py cadence.
REGISTRY: dict[str, CronSpec] = {
    s.name: s
    for s in [
        # Shares / files
        CronSpec(
            "expire_files", "shares", "Expire shares past their expiry and delete their files.", KIND_INTERVAL, 60
        ),
        CronSpec(
            "share_expiring_24h_warning", "shares", "Warn recipients about shares expiring soon.", KIND_INTERVAL, 60
        ),
        CronSpec(
            "quota_reconcile", "shares", "Reconcile per-user storage counters with the database.", KIND_INTERVAL, 60
        ),
        CronSpec(
            "cleanup_stale_uploads",
            "shares",
            "Reap uploads stuck mid-transfer and fail empty shares.",
            KIND_INTERVAL,
            60,
        ),
        CronSpec("cleanup_abandoned_uploads", "shares", "Sweep abandoned TUS upload temp files.", KIND_INTERVAL, 60),
        CronSpec(
            "purge_old_quarantine",
            "shares",
            "Delete infected quarantined files past retention.",
            KIND_DAILY,
            default_daily_time="02:13",
        ),
        CronSpec(
            "reclaim_orphaned_files",
            "shares",
            "Free bytes + quota from long-revoked/deleted shares.",
            KIND_DAILY,
            default_daily_time="02:51",
        ),
        CronSpec(
            "encrypt_existing_files",
            "shares",
            "Encrypt stored files not yet encrypted (encryption at rest) and delete the copies they replace.",
            KIND_INTERVAL,
            10,
        ),
        # Mail
        CronSpec("imap_poll", "mail", "Fetch the inbound mailbox over IMAP.", KIND_INTERVAL, 5),
        CronSpec(
            "rescan_inbound_attachments",
            "mail",
            "Re-scan inbound attachments left unscanned (e.g. after a ClamAV outage).",
            KIND_INTERVAL,
            60,
        ),
        # Maintenance
        CronSpec("cleanup_expired_tokens", "maintenance", "Revoke + delete expired auth tokens.", KIND_INTERVAL, 60),
        CronSpec(
            "cleanup_pending_invites",
            "maintenance",
            "Delete unused invites past retention.",
            KIND_DAILY,
            default_daily_time="02:15",
        ),
        CronSpec(
            "cleanup_read_notifications",
            "maintenance",
            "Delete old read notifications.",
            KIND_DAILY,
            default_daily_time="02:29",
        ),
        CronSpec(
            "prune_history",
            "maintenance",
            "Prune audit/download/email/login/inbound history past retention.",
            KIND_DAILY,
            default_daily_time="02:43",
        ),
        # Ops / system
        CronSpec("ops_check", "ops", "Scan recent cron + service health and alert admins.", KIND_INTERVAL, 60),
        CronSpec("disk_check", "ops", "Monitor free disk space and flip the low-storage flag.", KIND_INTERVAL, 60),
        CronSpec("anomaly_check", "ops", "Heuristic anomaly scan (mass-download / stuffing).", KIND_INTERVAL, 60),
        CronSpec("release_check", "ops", "Poll for new file:Heron releases.", KIND_INTERVAL, 1440),
        CronSpec(
            "drain_pending_update", "ops", "Apply a postponed update once in-flight transfers drain.", KIND_INTERVAL, 1
        ),
        CronSpec(
            "auto_update",
            "ops",
            "Install a newer release automatically, if enabled on Status & updates.",
            KIND_DAILY,
            default_daily_time="03:30",
        ),
        CronSpec(
            "announce_ready_shares",
            "shares",
            "Notify recipients once a share's uploads have finished.",
            KIND_INTERVAL,
            1,
        ),
        CronSpec("expire_secrets", "shares", "End expired secrets and destroy their content.", KIND_INTERVAL, 5),
        CronSpec(
            "analytics_aggregate",
            "ops",
            "Daily storage snapshot for the analytics trend.",
            KIND_DAILY,
            default_daily_time="02:05",
        ),
    ]
}


@dataclass(frozen=True)
class ResolvedSchedule:
    name: str
    group: str
    description: str
    enabled: bool
    kind: str
    interval_minutes: int
    daily_time: str
    # When true (and the error-alert feature is enabled), a failure of this job
    # emails admins via services/error_alert.py. Toggled per task on the
    # Scheduled tasks admin page; default off.
    alert_on_failure: bool = False


def _key(name: str, field: str) -> str:
    return f"cron.{name}.{field}"


def is_clock_key(key: str) -> bool:
    """A task's `last_run_at` stamp - the dispatcher's own clock, instance
    state rather than configuration (a config import keeps this instance's)."""
    return key.startswith("cron.") and key.endswith(".last_run_at")


def _clamp_interval(spec: CronSpec, value: int) -> int:
    return max(spec.min_interval_min, min(_MAX_INTERVAL_MIN, value))


def _source_worker_default(db: Session) -> bool:
    # Same default the alerter applies (error_alert._alert_source_enabled), so the
    # toggle on the Scheduled tasks page shows what will actually happen. Hardcoding
    # False here while the alerter defaulted to the global key would render every
    # task "off" on a page whose failures do alert.
    return settings_svc.get_bool(db, settings_svc.Keys.ERROR_ALERT_SOURCE_WORKER, default=True)


def _on_testing(db: Session) -> bool:
    from .auto_update import get_channel

    return get_channel(db) == "testing"


def _resolve(
    name: str, stored: Mapping[str, str], source_worker_default: bool, *, testing: bool = False
) -> ResolvedSchedule:
    """One task's schedule from its stored `cron.<name>.*` keys. Parsed with the
    same helpers `settings.get_bool`/`get_int` use, so a bulk read and a per-key
    read cannot disagree about what a stored string means. `testing`: the
    instance is on the testing channel (`TESTING_RELEASE_CHECK_MAX_MIN`)."""
    spec = REGISTRY[name]
    enabled = settings_svc.parse_bool(stored.get(_key(name, "enabled")), True)
    kind = stored.get(_key(name, "kind")) or spec.default_kind
    if kind not in _KINDS:
        kind = spec.default_kind
    interval = _clamp_interval(
        spec,
        settings_svc.parse_int(stored.get(_key(name, "interval_minutes")), spec.default_interval_min),
    )
    daily_time = stored.get(_key(name, "daily_time")) or spec.default_daily_time
    alert_on_failure = settings_svc.parse_bool(stored.get(_key(name, "alert_on_failure")), source_worker_default)
    if testing and name == RELEASE_CHECK:
        cap = TESTING_RELEASE_CHECK_MAX_MIN
        interval = min(interval, cap) if kind == KIND_INTERVAL else cap
        kind = KIND_INTERVAL
    return ResolvedSchedule(
        name=name,
        group=spec.group,
        description=spec.description,
        enabled=enabled,
        kind=kind,
        interval_minutes=interval,
        daily_time=daily_time,
        alert_on_failure=alert_on_failure,
    )


def effective(db: Session, name: str) -> ResolvedSchedule:
    """One task, two queries: its `cron.<name>.*` keys in one read (the trailing
    dot keeps `cron.foo.` from matching `cron.foo_bar.`) plus the global
    alerting default. It was six reads per task."""
    return _resolve(
        name,
        settings_svc.get_many(db, prefix=f"cron.{name}."),
        _source_worker_default(db),
        testing=name == RELEASE_CHECK and _on_testing(db),
    )


def _parse_last_run(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def get_last_run(db: Session, name: str) -> datetime | None:
    return _parse_last_run(settings_svc.get(db, _key(name, "last_run_at")))


@dataclass(frozen=True)
class ScheduleSnapshot:
    """Every task's schedule and last-run stamp from ONE settings read - for
    the admin pages that list all of them (two queries for the whole REGISTRY,
    where per-task reads cost seven each)."""

    schedules: dict[str, ResolvedSchedule]
    last_runs: dict[str, datetime | None]
    # What the admin stored, before the testing channel's hourly cap. The
    # Scheduled-tasks page edits THIS: showing the capped schedule in the form
    # meant saving the row (even just to flip its alert) wrote the cap as the
    # admin's own schedule, and it outlived a switch back to stable.
    configured: dict[str, ResolvedSchedule]


def snapshot(db: Session) -> ScheduleSnapshot:
    stored = settings_svc.get_many(db, prefix="cron.")
    sw_default = _source_worker_default(db)
    testing = _on_testing(db)
    return ScheduleSnapshot(
        schedules={name: _resolve(name, stored, sw_default, testing=testing) for name in REGISTRY},
        last_runs={name: _parse_last_run(stored.get(_key(name, "last_run_at"))) for name in REGISTRY},
        configured={name: _resolve(name, stored, sw_default) for name in REGISTRY},
    )


def mark_ran(db: Session, name: str, when: datetime | None = None) -> None:
    settings_svc.set_value(db, key=_key(name, "last_run_at"), value=(when or utc_now()).isoformat(), actor=None)


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        h, m = value.split(":", 1)
        return max(0, min(23, int(h))), max(0, min(59, int(m)))
    except ValueError, AttributeError:
        return 2, 0


def _zone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or "UTC")
    except ZoneInfoNotFoundError, ValueError:
        # Same widening as services/site.py: a path-shaped key raises
        # ValueError, and here it would kill the whole cron dispatcher rather
        # than one job.
        return ZoneInfo("UTC")


# How much early a job may be and still count as due.
#
# `cron_dispatch` ticks once a minute, takes `now` ONCE per tick, and stores that
# same value as `last_run_at`. So the elapsed time measured at the next tick is
# the tick spacing, which is a minute give or take the scheduler's own jitter -
# and whenever it lands marginally UNDER the interval the job is not due and
# waits a whole further tick. Measured on the reference instance before this
# slack existed: a 1-minute job ran every 91.4s (+52%), `drain_pending_update`
# every 82.0s, the 5-minute IMAP poll every 347.9s (+16%), hourly jobs every
# 3641s. Every interval job ran slower than its admin-facing cadence claimed,
# worst where the interval was shortest.
#
# 5s is chosen to be larger than any plausible tick jitter and far smaller than
# the 1-minute floor on `interval_minutes`, so the worst case is a job firing 8%
# early on the shortest possible interval rather than 52% late. Do NOT scale this
# to a fraction of the tick: half a tick (30s) would let a 1-minute job fire at
# 30s elapsed, which halves the shortest cadence instead of steadying it.
_DUE_SLACK = timedelta(seconds=5)


def _daily_slot_utc(day: date, h: int, m: int, tz: ZoneInfo) -> datetime:
    """The instant (naive UTC) of HH:MM on the local calendar `day`.

    Built from the DATE, never by `.replace(hour=...)` on the current local time.
    That kept `now`'s `fold`, so on the night the clocks go back an 02:xx slot
    existed twice and every daily job there ran twice (Europe/Vienna,
    2026-10-25). Inside the spring-forward gap the wall-clock check passed while
    the slot's UTC instant still lay ahead, so the job stayed due on every
    one-minute tick until that instant: 52 runs of the 02:51 job, possibly
    overlapping (measured in a replay of the dispatcher, 2026-10-10). Six of the
    seven daily defaults sit in that hour.

    `fold=0` (the default) makes an ambiguous time its FIRST occurrence and
    moves a nonexistent one forward by the gap (02:51 -> 03:51 local).
    """
    return datetime.combine(day, time(h, m), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def is_due(res: ResolvedSchedule, last_run_at: datetime | None, now_utc: datetime, tz_name: str) -> bool:
    """Pure due-ness check. ``last_run_at`` / ``now_utc`` are naive UTC. A None
    last_run_at means 'never seeded' -> not due (the dispatcher seeds first)."""
    if not res.enabled or last_run_at is None:
        return False
    if res.kind == KIND_INTERVAL:
        return (now_utc - last_run_at) >= timedelta(minutes=res.interval_minutes) - _DUE_SLACK
    # daily: due once today's HH:MM (site tz) has passed and nothing ran since.
    # Both sides are UTC instants - see _daily_slot_utc for why not wall clock.
    tz = _zone(tz_name)
    today = now_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()
    h, m = _parse_hhmm(res.daily_time)
    slot = _daily_slot_utc(today, h, m, tz)
    return now_utc >= slot and last_run_at < slot


def effective_cadence_minutes(db: Session, name: str) -> int:
    res = effective(db, name)
    return res.interval_minutes if res.kind == KIND_INTERVAL else 1440


def next_run_at(
    res: ResolvedSchedule, last_run_at: datetime | None, now_utc: datetime, tz_name: str
) -> datetime | None:
    """Best-effort next-run estimate for display (naive UTC)."""
    if not res.enabled:
        return None
    if res.kind == KIND_INTERVAL:
        base = last_run_at or now_utc
        return base + timedelta(minutes=res.interval_minutes)
    tz = _zone(tz_name)
    today = now_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()
    h, m = _parse_hhmm(res.daily_time)
    slot = _daily_slot_utc(today, h, m, tz)
    if now_utc >= slot:
        slot = _daily_slot_utc(today + timedelta(days=1), h, m, tz)
    return slot
