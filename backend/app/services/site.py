"""Site URL resolver - kv override beats the ``APP_URL`` env.

Every place that puts a fileHeron URL in front of a user (email
templates, public-link builders, in-app notification ``link_url``,
post-OIDC browser redirects) reads from here. The override lets an
admin change the deployed URL via the Settings UI without
restarting the container.

Two surfaces deliberately stay on the env value:

- ``services/webauthn.py`` RP origin allowlist - credentials are
  bound to the RP ID; runtime change silently invalidates every
  registered passkey.
- ``services/oidc.py`` redirect_uri builder - IdPs validate exact
  match against the URI registered at provider-config time;
  runtime change silently breaks SSO until the IdP allowlist is
  updated.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from ..config import settings as _env
from . import settings as settings_svc

DEFAULT_TIMEZONE = "UTC"


def get_site_url(db: Session) -> str:
    """Return the effective site URL for user-facing links. Always
    trailing-slash-stripped so callers can ``f"{get_site_url(db)}/x"``
    without doubling slashes."""
    override = settings_svc.get(db, settings_svc.Keys.SITE_URL)
    return (override or _env.APP_URL or "").rstrip("/")


def get_app_name(db: Session) -> str:
    """Effective brand name (admin-tunable kv override beats env APP_NAME).
    Used by the SPA brand surface (config-public) and notification emails."""
    override = settings_svc.get(db, settings_svc.Keys.APP_NAME)
    return override if override not in (None, "") else _env.APP_NAME


def default_formality(db: Session | None) -> str:
    """How the instance addresses someone who has not chosen a form: `formal`
    ("Sie") unless an admin switched it. The ONE default - mails, /me and the
    public config all read it here. Without a session (a few mail paths render
    without one) the environment's value stands."""
    from .. import languages
    from . import settings_registry

    informal = (
        settings_registry.effective(db, settings_registry.K.LANGUAGE_INFORMAL_DEFAULT)
        if db is not None
        else _env.LANGUAGE_INFORMAL_DEFAULT
    )
    return languages.INFORMAL if informal else languages.FORMAL


def effective_formality(db: Session | None, stored: str | None) -> str:
    """A person's own choice (`users.formality`), else the instance's default.
    A stored value that is no form of address reads as no choice."""
    from .. import languages

    return stored if stored in languages.FORMALITIES else default_formality(db)


def home_page_enabled(db: Session) -> bool:
    """Whether `/` shows the start page. Off unless an admin switched it on: it
    shipped on, and the first thing every person saw after signing in was a
    page with their name, their role and two links (promotion analysis, F-014).
    Off, people land on what was sent to them. The one default - /me, the
    landing-page check and the settings page all read it here."""
    return settings_svc.get_bool(db, settings_svc.Keys.HOME_PAGE_ENABLED, default=False)


def get_site_timezone(db: Session) -> str:
    """Return the effective site-wide display timezone as an IANA name.
    Defaults to ``"UTC"`` when unset. Falls back to ``"UTC"`` on a
    stored value that isn't a recognized zone - settings PUT validates
    on write, but a row hand-edited out-of-band must not crash readers
    (the read path runs on every email render and every page load)."""
    stored = settings_svc.get(db, settings_svc.Keys.SITE_TIMEZONE)
    if not stored:
        return DEFAULT_TIMEZONE
    try:
        ZoneInfo(stored)
    except ZoneInfoNotFoundError, ValueError:
        # An absolute path, an empty segment or a ".." key raises ValueError
        # rather than ZoneInfoNotFoundError, and this read sits on the anonymous
        # /api/config-public path the LOGIN PAGE needs - so one malformed
        # setting took the whole front door down with a 500 instead of falling
        # back to UTC (audit 2026-07-30).
        return DEFAULT_TIMEZONE
    return stored
