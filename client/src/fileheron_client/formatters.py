"""Pure-Python formatters for share / file / time values.

Kept out of ``ui/`` so tests can import these without tkinter, which the
Linux CI leg does not have."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Optional

# The instance's timezone, once the client has read /api/config-public. The SPA
# renders AND interprets every wall-clock time in it, and the client used the
# machine's local zone for both - so a laptop on America/New_York against a
# Europe/Vienna instance was six hours out in each direction, with no zone label
# on either client surface to reveal it (audit #2).
_display_tz: Optional[tzinfo] = None
_display_tz_name: str = ""


def timezone_database_problem() -> Optional[str]:
    """None if a real IANA zone can be resolved, else why not.

    Windows ships no time-zone database, so `ZoneInfo` raises there unless the
    `tzdata` package is installed AND bundled into the .exe - and when it does,
    `set_display_timezone` falls back to local time, silently. That is the whole
    feature failing closed on the only platform this client runs on, and it
    shipped as client-v1.3.0.

    Lives HERE rather than in `__main__._selfcheck` so it can be executed by the
    test suite: importing `__main__` pulls in the GUI stack, which headless CI
    has no Tk for - which is precisely why the frozen-bundle check could not be
    exercised anywhere before the release runner.
    """
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo("Europe/Vienna")
    except Exception as exc:
        return (
            f"the IANA time-zone database is unavailable ({type(exc).__name__}: "
            f"{exc}) - every timestamp would render in this machine's local zone "
            "instead of the instance's"
        )
    return None


def set_display_timezone(name: Optional[str]) -> None:
    """Adopt the instance's timezone. Unknown or missing -> stay local."""
    global _display_tz, _display_tz_name
    if not name:
        _display_tz, _display_tz_name = None, ""
        return
    try:
        from zoneinfo import ZoneInfo

        _display_tz = ZoneInfo(name)
        _display_tz_name = name
    except Exception:
        _display_tz, _display_tz_name = None, ""


def display_timezone() -> Optional[tzinfo]:
    return _display_tz


def timezone_label() -> str:
    """The zone every rendered timestamp is in, for the UI to show beside
    them.

    The fallback (no instance zone reported) is a UTC OFFSET, not ``%Z``.
    ``%Z`` is whatever the platform says: a short abbreviation like ``CEST`` on
    Linux, but a long localized name on Windows - "Mitteleuropaeische
    Sommerzeit" under a German system locale - decoded through the ANSI code
    page, so it can arrive as mojibake and it overflows the label it sits in.
    An offset means the same thing on both, in the same width, and cannot be
    mis-decoded.
    """
    if _display_tz_name:
        return _display_tz_name
    local = datetime.now().astimezone()
    offset = local.utcoffset()
    if offset is None:  # pragma: no cover - astimezone() always sets one
        return "local time"
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, minutes = divmod(abs(total) // 60, 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def to_local(value: datetime) -> datetime:
    """Coerce a timestamp to the display timezone: the SITE timezone once the
    server has said which (`set_display_timezone`, at sign-in), else the
    machine's local one.

    The backend stores + serialises timestamps as naive UTC (finding C5).
    Rendering them verbatim showed a non-UTC user a wall-clock time offset
    from their own, with no tz label. Treat a naive value as UTC, then
    convert; an already-aware value is just converted."""
    aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(_display_tz) if _display_tz else aware.astimezone()


def expiry_prefill(current: Optional[datetime]) -> datetime:
    """The wall-clock time an expiry editor starts from, in the display zone:
    the share's own expiry, else a week from now. The server sends naive UTC,
    and the editor's fields are labelled with the instance zone - filled with
    the UTC digits, an untouched OK moved the expiry by the zone's offset."""
    if current is not None:
        return to_local(current)
    return (datetime.now(tz=_display_tz) if _display_tz else datetime.now()) + timedelta(days=7)


def expiry_from_fields(day: date, hour: int, minute: int) -> datetime:
    """The expiry an editor's date + HH:MM mean: read in the zone they are
    shown in (naive, i.e. the machine's, when the server reported none)."""
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=_display_tz)


def format_datetime(value: datetime) -> str:
    """Render a non-nullable timestamp (e.g. created_at) in the display timezone."""
    return to_local(value).strftime("%Y-%m-%d %H:%M")


def format_expiry(value: Optional[datetime]) -> str:
    """Render a share's ``expires_at`` (in local time) for the detail
    dialog + list view.

    ``None`` is intentional in the backend (v1.1.4 "Never" preset) -
    render it as the word ``"Never"`` rather than an em-dash or empty
    string so the row reads as a deliberate choice, not missing data."""
    if value is None:
        from .i18n import t as _t

        return _t("common.never")
    return to_local(value).strftime("%Y-%m-%d %H:%M")


# --- Download rate / ETA (per-file progress readout) ------------------------


def format_size(n_bytes: float) -> str:
    """Human-readable size, e.g. ``"12.3 MB"``: whole bytes, one decimal
    above. The one byte ladder - `ui/widgets.human_size` and `format_rate` each
    had their own, the way the SPA had two before it folded them
    (audit 2026-11-08). Lives here so it stays free of tkinter."""
    n = max(0.0, float(n_bytes))
    units = ("B", "KB", "MB", "GB", "TB")
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024
        i += 1
    return f"{n:.0f} {units[i]}" if i == 0 else f"{n:.1f} {units[i]}"


def format_rate(bytes_per_sec: float) -> str:
    """Human-readable transfer rate, e.g. ``"12.3 MB/s"``."""
    return f"{format_size(bytes_per_sec)}/s"


def format_eta(seconds: Optional[float]) -> str:
    """``"0:42"`` / ``"1:23:45"``; em-dash when unknown or non-positive."""
    if seconds is None or seconds <= 0 or seconds != seconds:  # None / <=0 / NaN
        return "-"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


class RateEstimator:
    """Smoothed transfer-rate + ETA from periodic ``(done, total)`` samples.

    Progress callbacks are coalesced to a few per second, so a raw delta would
    read jittery; an exponential moving average over a small sampling window
    keeps the displayed rate steady. ``now`` is injectable for tests."""

    def __init__(self, *, window: float = 0.3, alpha: float = 0.3) -> None:
        self._window = window
        self._alpha = alpha
        self._t0: Optional[float] = None
        self._last_t: Optional[float] = None
        self._last_done = 0
        self._ema: Optional[float] = None

    def update(self, done: int, total: int, *, now: Optional[float] = None) -> tuple[float, Optional[float]]:
        """Return ``(rate_bytes_per_sec, eta_seconds_or_None)``."""
        t = time.monotonic() if now is None else now
        if self._t0 is None:
            self._t0 = t
            self._last_t = t
            self._last_done = done
        dt = t - (self._last_t if self._last_t is not None else t)
        if dt >= self._window:
            inst = max(0.0, (done - self._last_done) / dt)
            self._ema = inst if self._ema is None else (self._alpha * inst + (1 - self._alpha) * self._ema)
            self._last_t = t
            self._last_done = done
        rate = self._ema
        if rate is None:
            elapsed = t - self._t0
            rate = (done / elapsed) if elapsed > 0 else 0.0
        eta: Optional[float] = None
        if rate > 0 and total > 0 and done < total:
            eta = (total - done) / rate
        return rate, eta
