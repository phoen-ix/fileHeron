"""Sign-in-from-new-device alerts.

Wraps the existing `_record_login_device` machinery (Phase 1b stored
the rows; Phase 7 fires the email/notification). The detection itself
already runs inside `services/auth.py` - this module is just the
dispatcher hook.

Triggered after a successful login when `_record_login_device` returns
True (i.e., a new (UA fingerprint, IP geohash) tuple). Patch-version
UA changes are already suppressed by `utils/ua_fingerprint.py` so a
Chrome auto-update doesn't fire an alert.
"""

from __future__ import annotations

import logging
import re

from fastapi import Request
from sqlalchemy.orm import Session

from ..models.notification import NotificationCategory
from ..models.user import User
from ..utils.client_ip import get_client_ip
from ..utils.timeutil import utc_now
from . import notification as notif_svc
from . import phrases

logger = logging.getLogger("fileheron.login_alert")


def fire_new_device_alert(
    db: Session,
    *,
    user: User,
    request: Request | None,
    via: str,
) -> None:
    """Best-effort: dispatch the notification but never fail the login.
    Caller has already inserted the KnownDevice row + audited."""
    try:
        ip = (get_client_ip(request) if request else None) or ""
        ua = (request.headers.get("user-agent", "") if request else "") or ""
        from . import site as site_svc

        account_url = f"{site_svc.get_site_url(db)}/account"
        payload = {
            "display_name": user.display_name,
            "via": via,
            # Real client IP (request.client.host is the true client IP -
            # uvicorn runs --proxy-headers and Traefik overwrites XFF). The
            # /24 geohash still backs new-device dedup in auth.py; only the
            # alert surfaces the raw IP.
            "ip_address": ip,
            "user_agent": ua,  # raw header; template gates on truthiness
            "at": utc_now(),
            "account_url": account_url,
        }
        # Worded per reader: "Chrome 135 on Windows" stood in the German mail.
        ua_key, ua_values = _ua_phrase(ua)
        phrases.say(payload, "ua_summary", ua_key, **ua_values)
        if not ip:
            phrases.say(payload, "ip_address", "unknown")
        notif_svc.dispatch(
            db,
            user=user,
            category=NotificationCategory.login_alert,
            payload=payload,
            link_url=account_url,
            email_to=user.email,
        )
    except Exception:
        logger.exception("login_alert dispatch failed for user_id=%d", user.id)


# Browser major-version extractors, keyed by the name picked below. Safari
# reports its own version as `Version/NN` (`Safari/605` is the engine), and
# Edge's `Edg.../NN` is matched before the Chrome token it also carries.
_UA_VERSION_RES = {
    "Firefox": re.compile(r"Firefox/(\d+)"),
    "Edge": re.compile(r"Edg[A-Za-z]*/(\d+)"),
    "Chrome": re.compile(r"Chrome/(\d+)"),
    "Safari": re.compile(r"Version/(\d+)"),
}


def _ua_parts(ua: str) -> tuple[str | None, str | None]:
    """(browser, system) read from a User-Agent header, each None when it is
    not recognised. The browser carries its MAJOR version when detectable; the
    system's *version* is intentionally omitted (browsers freeze/spoof it)."""
    if not ua:
        return None, None
    lower = ua.lower()
    browser: str | None
    if "firefox" in lower:
        browser = "Firefox"
    elif "edg" in lower:
        browser = "Edge"
    elif "chrome" in lower:
        browser = "Chrome"
    elif "safari" in lower:
        browser = "Safari"
    else:
        browser = None
    # iOS UAs carry "like Mac OS X", so the iPhone/iPad check MUST precede the
    # macOS check or every iOS device is mislabelled macOS.
    os_name: str | None
    if "iphone" in lower or "ipad" in lower or "ios" in lower:
        os_name = "iOS"
    elif "mac os" in lower or "macos" in lower:
        os_name = "macOS"
    elif "windows" in lower:
        os_name = "Windows"
    elif "android" in lower:
        os_name = "Android"
    elif "linux" in lower:
        os_name = "Linux"
    else:
        os_name = None
    pattern = _UA_VERSION_RES.get(browser or "")
    m = pattern.search(ua) if pattern else None
    return (f"{browser} {m.group(1)}" if browser and m else browser), os_name


def _ua_phrase(ua: str) -> tuple[str, dict]:
    """The phrase (key, values) that words a User-Agent for a reader:
    "Firefox 128 on Windows", "a browser on macOS", "unknown browser"."""
    browser, os_name = _ua_parts(ua)
    if not ua:
        return "ua.unknown_browser", {}
    return "ua.on", {
        "browser": browser or phrases.recipe("ua.browser"),
        "os": os_name or phrases.recipe("ua.unknown_os"),
    }


def _summarize_ua(ua: str) -> str:
    """The English wording, for logs and audit rows."""
    key, values = _ua_phrase(ua)
    return phrases.text("en", key, **values)
