"""Friendly placeholder registry for admin-editable email templates (v1.25.0).

Admins author email bodies/subjects with friendly tokens like ``[SENDER]`` or
``[SHARE_LINK]`` instead of raw Jinja. This module is the single source of truth
mapping each template's tokens to the underlying render-context keys, and turns a
render context into the concrete substitution values.

Security notes:
- ``build_substitutions`` returns two value maps - ``text_values`` (raw, for the
  plain-text part and the subject) and ``html_values`` (HTML-escaped for text
  tokens, attribute-escaped URLs) so user-controlled values can never inject
  markup into the HTML body.
- ``auth_link`` tokens carry one-time tokens; their value keeps the canonical URL
  path (e.g. ``/reset-password/<token>``) so ``mail_log`` masking still redacts
  them at rest. The senders already build these links - we only pass them through.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from babel.dates import format_date, format_time
from babel.numbers import format_decimal

from .. import languages
from . import phrases

DEFAULT_TIMEZONE = "UTC"

# A friendly token: bracketed uppercase ASCII. Used to scan a body/subject.
TOKEN_RE = re.compile(r"\[[A-Z_]+\]")


@dataclass(frozen=True)
class Placeholder:
    token: str  # e.g. "[SHARE_LINK]" - what the admin types
    # Its name and one-line help are the phrases `placeholder.<key>.label` and
    # `.help`, worded for the admin who reads the list (`placeholders_for_ui`).
    key: str
    context_key: str  # key in the render ctx this maps to
    kind: str = "text"  # "text" | "url" | "datetime" | "size"
    required: bool = False  # PUT validation rejects a body missing this token
    auth_link: bool = False  # value is a one-time-token link (keep canonical path)


@dataclass(frozen=True)
class TemplateSpec:
    slug: str
    group: str  # UI grouping: "shares" | "secrets" | "account" | "security" | "system"
    placeholders: tuple[Placeholder, ...] = field(default_factory=tuple)


# Available in every template.
_COMMON: tuple[Placeholder, ...] = (
    Placeholder("[APP_NAME]", "app_name", "app_name"),
    Placeholder("[APP_URL]", "app_url", "app_url", kind="url"),
)


def _p(*placeholders: Placeholder) -> tuple[Placeholder, ...]:
    return _COMMON + placeholders


# Friendly tokens reused across templates, defined once for consistency.
_RECIPIENT = Placeholder("[RECIPIENT]", "recipient", "recipient_name")
_SENDER = Placeholder("[SENDER]", "sender", "sender_name")
_SUBJECT = Placeholder("[SUBJECT]", "subject", "subject")
_SHARE_LINK = Placeholder("[SHARE_LINK]", "share_link", "share_url", kind="url")
_LABEL = Placeholder("[LABEL]", "label", "label")
_SECRET_LINK = Placeholder(
    "[SECRET_DETAILS_LINK]",
    "secret_page",
    "secret_url",
    kind="url",
)
_REQUESTER = Placeholder(
    "[REQUESTER]",
    "requester",
    "requester_name",
)
_ASKED_FOR = Placeholder("[ASKED_FOR]", "asked_for", "label")
_NOTE = Placeholder("[NOTE]", "note", "note")
_SECRET_STATUS = Placeholder(
    "[SECRET_DETAILS_LINK]",
    "secret_status_page",
    "secret_url",
    kind="url",
)


REGISTRY: dict[str, TemplateSpec] = {
    # ---- Shares -----------------------------------------------------------
    "share_created": TemplateSpec(
        "share_created",
        "shares",
        _p(
            _SENDER,
            _RECIPIENT,
            Placeholder("[FILE_COUNT]", "file_count", "file_count"),
            _SUBJECT,
            Placeholder("[MESSAGE]", "message", "message"),
            Placeholder("[EXPIRES_AT]", "expires_share", "expires_at", kind="datetime"),
            _SHARE_LINK,
        ),
    ),
    # Sent to an address with NO account (share.external_recipients.enabled).
    # The link is the share's public link - a bearer credential - so it is an
    # auth_link: it must keep the canonical `/d/<token>` path mail_log masks.
    # Never a password placeholder: the password is not in the mail.
    "share_link_external": TemplateSpec(
        "share_link_external",
        "shares",
        _p(
            _SENDER,
            Placeholder("[FILE_COUNT]", "file_count", "file_count"),
            _SUBJECT,
            Placeholder("[MESSAGE]", "message", "message"),
            Placeholder("[EXPIRES_AT]", "expires_share", "expires_at", kind="datetime"),
            Placeholder(
                "[DOWNLOAD_LINK]",
                "download_link",
                "link_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "share_files_added": TemplateSpec(
        "share_files_added",
        "shares",
        _p(
            _SENDER,
            _RECIPIENT,
            Placeholder("[FILE_COUNT]", "added_file_count", "added_count"),
            _SUBJECT,
            _SHARE_LINK,
        ),
    ),
    "share_expiring": TemplateSpec(
        "share_expiring",
        "shares",
        _p(
            _RECIPIENT,
            _SUBJECT,
            Placeholder("[EXPIRES_AT]", "expires_share", "expires_at", kind="datetime"),
            _SHARE_LINK,
        ),
    ),
    "share_pending_approval": TemplateSpec(
        "share_pending_approval",
        "shares",
        _p(
            _SENDER,
            _RECIPIENT,
            _SUBJECT,
            _SHARE_LINK,
        ),
    ),
    "share_approved": TemplateSpec(
        "share_approved",
        "shares",
        _p(
            _RECIPIENT,
            _SUBJECT,
            _SHARE_LINK,
        ),
    ),
    "share_rejected": TemplateSpec(
        "share_rejected",
        "shares",
        _p(
            _RECIPIENT,
            _SUBJECT,
            Placeholder("[REASON]", "reject_reason", "reason"),
            _SHARE_LINK,
        ),
    ),
    "share_files_discarded": TemplateSpec(
        "share_files_discarded",
        "shares",
        _p(
            _RECIPIENT,
            _SUBJECT,
            Placeholder("[REASON]", "discard_reason", "reason"),
            _SHARE_LINK,
        ),
    ),
    "public_link_downloaded": TemplateSpec(
        "public_link_downloaded",
        "shares",
        _p(
            Placeholder("[OWNER]", "owner", "owner_name"),
            _SUBJECT,
            Placeholder("[FILENAME]", "filename_downloaded", "filename"),
            Placeholder(
                "[FILE_SIZE]",
                "file_size",
                "size_bytes",
                kind="size",
            ),
            Placeholder("[DOWNLOADED_AT]", "downloaded_at", "at", kind="datetime"),
            Placeholder(
                "[DOWNLOADS_REMAINING]",
                "downloads_remaining",
                "downloads_remaining",
            ),
            _SHARE_LINK,
        ),
    ),
    # ---- Secrets (v2.24.0) -------------------------------------------------
    # Never a placeholder for the content, or for the passphrase: neither is in
    # any render context. [LABEL] is what the sender chose to show.
    "secret_received": TemplateSpec(
        "secret_received",
        "secrets",
        _p(
            _SENDER,
            _RECIPIENT,
            _LABEL,
            Placeholder("[EXPIRES_AT]", "expires_secret", "expires_at", kind="datetime"),
            Placeholder("[MAX_VIEWS]", "max_views", "max_views"),
            _SECRET_LINK,
        ),
    ),
    # Mailed to an address with NO account. The link is the secret for whoever
    # opens it - an auth_link: the token rides `{SECRET_LINK_BASE_PATH}#<token>`,
    # the shape mail_log masks. Never a passphrase placeholder.
    "secret_link_external": TemplateSpec(
        "secret_link_external",
        "secrets",
        _p(
            _SENDER,
            _LABEL,
            Placeholder("[EXPIRES_AT]", "expires_secret", "expires_at", kind="datetime"),
            Placeholder("[MAX_VIEWS]", "max_views", "max_views"),
            Placeholder(
                "[SECRET_LINK]",
                "secret_link",
                "link_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "secret_viewed": TemplateSpec(
        "secret_viewed",
        "secrets",
        _p(
            _RECIPIENT,
            _LABEL,
            Placeholder("[VIEWER]", "viewer", "viewer"),
            Placeholder("[VIEWED_AT]", "viewed_at", "at", kind="datetime"),
            Placeholder("[VIEWS_LEFT]", "views_left", "views_left"),
            Placeholder("[IP]", "ip_view", "ip"),
            _SECRET_STATUS,
        ),
    ),
    "secret_ended": TemplateSpec(
        "secret_ended",
        "secrets",
        _p(
            _RECIPIENT,
            _LABEL,
            Placeholder("[VIEWS_USED]", "views_used", "views_used"),
            _SECRET_STATUS,
        ),
    ),
    # Secret requests: someone asks for a secret. [ASKED_FOR] and [NOTE] are what
    # the requester chose to show whoever answers - never the answer itself.
    "secret_requested": TemplateSpec(
        "secret_requested",
        "secrets",
        _p(
            _RECIPIENT,
            _REQUESTER,
            _ASKED_FOR,
            _NOTE,
            Placeholder("[OPEN_UNTIL]", "open_until", "expires_at", kind="datetime"),
            Placeholder(
                "[REQUEST_LINK]",
                "request_link",
                "request_url",
                kind="url",
            ),
        ),
    ),
    # Mailed to an address with NO account. Whoever holds the link answers in
    # the requester's name - an auth_link: the token rides
    # `{REQUEST_LINK_BASE_PATH}#<token>`, the shape mail_log masks.
    "secret_request_external": TemplateSpec(
        "secret_request_external",
        "secrets",
        _p(
            _REQUESTER,
            _ASKED_FOR,
            _NOTE,
            Placeholder("[OPEN_UNTIL]", "open_until", "expires_at", kind="datetime"),
            Placeholder(
                "[ANSWER_LINK]",
                "answer_link",
                "link_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "secret_request_update": TemplateSpec(
        "secret_request_update",
        "secrets",
        _p(
            _RECIPIENT,
            _ASKED_FOR,
            Placeholder(
                "[ANSWERED_BY]",
                "answered_by",
                "answered_by",
            ),
            Placeholder(
                "[SECRET_DETAILS_LINK]",
                "answer_page",
                "secret_url",
                kind="url",
            ),
        ),
    ),
    "file_quarantined": TemplateSpec(
        "file_quarantined",
        "shares",
        _p(
            Placeholder("[UPLOADER]", "uploader", "uploader_name"),
            Placeholder("[FILENAME]", "filename_quarantined", "filename"),
            Placeholder("[THREAT]", "threat", "signature"),
        ),
    ),
    "file_quarantine_released": TemplateSpec(
        "file_quarantine_released",
        "shares",
        _p(
            Placeholder("[UPLOADER]", "uploader", "uploader_name"),
            Placeholder("[FILENAME]", "filename_released", "filename"),
            _SHARE_LINK,
        ),
    ),
    "file_quarantine_purged": TemplateSpec(
        "file_quarantine_purged",
        "shares",
        _p(
            Placeholder("[UPLOADER]", "uploader", "uploader_name"),
            Placeholder("[FILENAME]", "filename_removed", "filename"),
        ),
    ),
    # ---- Account ----------------------------------------------------------
    "account_created": TemplateSpec(
        "account_created",
        "account",
        _p(
            Placeholder("[INVITER]", "inviter", "inviter_name"),
            Placeholder("[INVITEE]", "invitee", "invitee_name"),
            Placeholder("[ROLE]", "role", "invitee_role"),
            Placeholder("[ACCOUNT_LINK]", "account_link_users", "account_url", kind="url"),
        ),
    ),
    "login_alert": TemplateSpec(
        "login_alert",
        "account",
        _p(
            Placeholder("[RECIPIENT]", "recipient_owner", "display_name"),
            Placeholder("[LOGIN_AT]", "login_at", "at", kind="datetime"),
            Placeholder("[METHOD]", "method", "via"),
            Placeholder("[DEVICE]", "device", "ua_summary"),
            Placeholder("[IP]", "ip_signin", "ip_address"),
            Placeholder("[USER_AGENT]", "user_agent", "user_agent"),
            Placeholder("[ACCOUNT_LINK]", "account_link_sessions", "account_url", kind="url"),
        ),
    ),
    "oidc_linked": TemplateSpec(
        "oidc_linked",
        "account",
        _p(
            Placeholder("[RECIPIENT]", "recipient_owner", "user_name"),
            Placeholder("[PROVIDER]", "provider", "provider_name"),
            Placeholder("[ACCOUNT_LINK]", "account_link_settings", "account_url", kind="url"),
        ),
    ),
    "session_evicted": TemplateSpec(
        "session_evicted",
        "account",
        _p(
            Placeholder("[RECIPIENT]", "recipient_owner", "display_name"),
            Placeholder("[SESSION_COUNT]", "session_count", "count"),
            Placeholder("[SESSION_CAP]", "session_cap", "cap"),
        ),
    ),
    # ---- Security / auth (token-bearing) ----------------------------------
    "verify": TemplateSpec(
        "verify",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder(
                "[VERIFY_LINK]",
                "verify_link",
                "verify_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "reset_password": TemplateSpec(
        "reset_password",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder(
                "[RESET_LINK]",
                "reset_link",
                "reset_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "invite": TemplateSpec(
        "invite",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient_invited", "display_name_hint"),
            Placeholder("[INVITER]", "inviter", "inviter_display_name"),
            Placeholder(
                "[INVITE_LINK]",
                "invite_link",
                "register_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
            Placeholder("[EXPIRES_AT]", "invite_valid_until", "expires_at", kind="datetime"),
        ),
    ),
    "lockout_warning": TemplateSpec(
        "lockout_warning",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder("[LOCKED_UNTIL]", "locked_until", "locked_until", kind="datetime"),
            Placeholder("[IP]", "ip_failed_signins", "ip_hint"),
            Placeholder("[RESET_LINK]", "password_help_link", "reset_url", kind="url"),
        ),
    ),
    "email_change_confirm": TemplateSpec(
        "email_change_confirm",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder("[NEW_EMAIL]", "new_email", "new_email"),
            Placeholder(
                "[CONFIRM_LINK]",
                "confirm_link_address",
                "confirm_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
        ),
    ),
    "email_change_verify_old": TemplateSpec(
        "email_change_verify_old",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder("[NEW_EMAIL]", "new_email", "new_email"),
            Placeholder(
                "[CONFIRM_LINK]",
                "confirm_link_change",
                "confirm_url",
                kind="url",
                required=True,
                auth_link=True,
            ),
            Placeholder(
                "[CANCEL_LINK]",
                "cancel_link",
                "cancel_url",
                kind="url",
                auth_link=True,
            ),
        ),
    ),
    "email_change_alert": TemplateSpec(
        "email_change_alert",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder("[NEW_EMAIL]", "new_email", "new_email"),
            Placeholder(
                "[CANCEL_LINK]",
                "cancel_link_optional",
                "cancel_url",
                kind="url",
                auth_link=True,
            ),
            Placeholder("[RESET_LINK]", "password_help_link", "reset_url", kind="url"),
        ),
    ),
    "email_change_completed": TemplateSpec(
        "email_change_completed",
        "security",
        _p(
            Placeholder("[RECIPIENT]", "recipient", "display_name"),
            Placeholder("[NEW_EMAIL]", "new_email_current", "new_email"),
            Placeholder("[LOGIN_LINK]", "login_link", "login_url", kind="url"),
        ),
    ),
    # ---- System -----------------------------------------------------------
    "release_available": TemplateSpec(
        "release_available",
        "system",
        _p(
            _RECIPIENT,
            Placeholder("[VERSION]", "version", "version"),
            Placeholder("[RUNNING_VERSION]", "running_version", "running_version"),
            Placeholder("[RELEASE_LINK]", "release_link", "release_url", kind="url"),
        ),
    ),
}


# ---------------------------------------------------------------------------
# Datetime formatting (single source - email.py's Jinja filter delegates here).
# ---------------------------------------------------------------------------


def format_dt_locale(value, locale_code: str = "en", tz_name: str | None = None) -> str:
    """Format a (naive UTC or aware) datetime in the recipient locale + site tz.
    Mirrors the long-standing email date convention: locale date style, 24h time,
    explicit timezone suffix."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError, TypeError:
            # Non-datetime input (e.g. a friendly [TOKEN] used when seeding the
            # editor's default body) - pass it through unchanged.
            return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    name = tz_name or DEFAULT_TIMEZONE
    try:
        tz = ZoneInfo(name)
    except ZoneInfoNotFoundError:
        name = DEFAULT_TIMEZONE
        tz = ZoneInfo(DEFAULT_TIMEZONE)
    locale_str = languages.babel_of(locale_code)
    local = dt.astimezone(tz)
    rendered = (
        f"{format_date(local, format='medium', locale=locale_str)}, "
        f"{format_time(local, format='HH:mm:ss', locale=locale_str)}"
    )
    return f"{rendered} ({name})"


_SIZE_UNITS = ("B", "KB", "MB", "GB", "TB")


def format_size(value, locale_code: str = "en") -> str:
    """A byte count as a person reads it, in the reader's number format:
    "38.6 MB", German "38,6 MB". Whole numbers for bytes and from 100 up, one
    decimal below - the web app's rule (`utils/bytes.ts`). A mail said
    "Size: 40476672 bytes". Anything that is not a number passes through."""
    try:
        size = float(value)
    except TypeError, ValueError:
        return "" if value is None else str(value)
    unit = 0
    while size >= 1024 and unit < len(_SIZE_UNITS) - 1:
        size /= 1024
        unit += 1
    pattern = "#,##0" if unit == 0 or size >= 100 else "#,##0.0"
    return f"{format_decimal(size, format=pattern, locale=languages.babel_of(locale_code))} {_SIZE_UNITS[unit]}"


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------


def is_editable(slug: str) -> bool:
    return slug in REGISTRY


def known_tokens(slug: str) -> set[str]:
    spec = REGISTRY.get(slug)
    return {p.token for p in spec.placeholders} if spec else set()


def required_tokens(slug: str) -> set[str]:
    spec = REGISTRY.get(slug)
    return {p.token for p in spec.placeholders if p.required} if spec else set()


def url_tokens(slug: str) -> set[str]:
    """Tokens whose value is a URL (substituted into hrefs before sanitize)."""
    spec = REGISTRY.get(slug)
    return {p.token for p in spec.placeholders if p.kind == "url"} if spec else set()


def auth_link_tokens(slug: str) -> set[str]:
    """Tokens whose value is a one-time credential link. Never in a subject: the
    mail log, audit rows and logs keep subjects, and only bodies are masked."""
    spec = REGISTRY.get(slug)
    return {p.token for p in spec.placeholders if p.auth_link} if spec else set()


def tokens_in(text: str | None) -> set[str]:
    return set(TOKEN_RE.findall(text or ""))


def placeholders_for_ui(slug: str, code: str = languages.BASE) -> list[dict]:
    """A template's tokens with their name and help worded for the admin who
    reads the list (`code` is their message locale). Both were English
    literals here and read so on a German Email templates page."""
    spec = REGISTRY.get(slug)
    if not spec:
        return []
    return [
        {
            "token": p.token,
            "label": phrases.text(code, f"placeholder.{p.key}.label"),
            "description": phrases.text(code, f"placeholder.{p.key}.help"),
            "kind": p.kind,
            "required": p.required,
        }
        for p in spec.placeholders
    ]


def _format_value(p: Placeholder, ctx: dict, *, locale_code: str, tz_name: str, app_url: str, app_name: str) -> str:
    """Resolve one placeholder to its raw (un-escaped) string value."""
    if p.context_key == "app_name":
        return app_name
    if p.context_key == "app_url":
        return app_url
    raw = ctx.get(p.context_key)
    if raw is None:
        return ""
    if p.kind == "datetime":
        return format_dt_locale(raw, locale_code, tz_name)
    if p.kind == "size":
        return format_size(raw, locale_code)
    return str(raw)


def build_substitutions(
    slug: str,
    ctx: dict,
    *,
    locale_code: str,
    app_url: str,
    app_name: str,
    site_timezone: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return (text_values, html_values) keyed by token.

    text_values are raw (plain-text body + subject). html_values are
    HTML-escaped for text tokens and attribute-escaped for URL tokens, so a
    user-controlled value can never introduce markup into the HTML body."""
    spec = REGISTRY.get(slug)
    text_values: dict[str, str] = {}
    html_values: dict[str, str] = {}
    if not spec:
        return text_values, html_values
    for p in spec.placeholders:
        raw = _format_value(
            p,
            ctx,
            locale_code=locale_code,
            tz_name=site_timezone,
            app_url=app_url,
            app_name=app_name,
        )
        text_values[p.token] = raw
        # quote=True escapes quotes too, making it safe inside an href="" attr.
        html_values[p.token] = html.escape(raw, quote=True)
    return text_values, html_values


def _public_link_base_path() -> str:
    from ..config import settings

    return settings.PUBLIC_LINK_BASE_PATH


def _secret_link_base_path() -> str:
    from ..config import settings

    return settings.SECRET_LINK_BASE_PATH


def _request_link_base_path() -> str:
    from ..config import settings

    return settings.REQUEST_LINK_BASE_PATH


def sample_ctx(slug: str, *, app_url: str) -> dict:
    """Realistic render context for preview / test-send. Keyed by the underlying
    context keys (so it flows through build_substitutions unchanged). Auth links
    use the canonical path with a dummy token so masking is exercised too."""
    from ..utils.timeutil import utc_now
    from . import email as email_svc

    soon = utc_now()
    base = {
        "sender_name": "Ada Lovelace",
        "recipient_name": "Grace Hopper",
        "display_name": "Grace Hopper",
        "display_name_hint": "Grace Hopper",
        "user_name": "Grace Hopper",
        "owner_name": "Grace Hopper",
        "inviter_name": "Ada Lovelace",
        "inviter_display_name": "Ada Lovelace",
        "invitee_name": "Grace Hopper",
        "invitee_role": "employee",
        "file_count": 3,
        "added_count": 2,
        "subject": "Q2 designs",
        "message": "Here are the files we discussed.",
        "reason": "Please remove the internal pricing sheet before sharing.",
        "expires_at": soon,
        "at": soon,
        "filename": "designs.zip",
        # `signature` + `uploader_name` are file_quarantined's [THREAT]/[UPLOADER].
        # They were absent, and _format_value returns "" for a missing key - so the
        # admin preview and test-send of that template rendered both as blanks.
        "signature": "Eicar-Test-Signature",
        "uploader_name": "Grace Hopper",
        # Set on every copy admin_alerts.notify_admins sends; file_quarantined
        # then names the uploader instead of addressing them. The preview shows
        # the uploader's copy.
        "for_admin": False,
        # file_quarantine_released says so only when the release put the share back.
        "share_restored": True,
        # smtp_test is the one template whose body prints `now`.
        "now": soon,
        "size_bytes": 1048576,
        "downloads_remaining": 4,
        "provider_name": "Microsoft Entra ID",
        "via": "password",
        "ua_summary": "Firefox 128 on Windows",
        "ip_hint": "203.0.113.0",
        "ip_address": "203.0.113.42",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Gecko/20100101 Firefox/128.0",
        "count": 1,
        "cap": 10,
        "new_email": "grace.hopper@example.com",
        # Branch selectors the email_change_* templates switch on. They were absent,
        # so every one resolved to Undefined -> falsy, and the preview could only
        # ever show one side of each branch. False is what Undefined already meant,
        # so naming them changes no rendering - it just makes the context honest.
        "by_admin": False,
        "applied": False,
        "oidc_reset": False,
        "locked_until": "2026-06-06T15:30:00",
        "version": "1.25.0",
        "running_version": "1.24.0",
        "share_url": f"{app_url}/s/SAMPLE",
        "account_url": f"{app_url}/admin/users/1",
        "login_url": f"{app_url}/login",
        "release_url": f"{app_url}/admin/system",
        # auth links - canonical paths with a dummy token
        "verify_url": email_svc.verify_email_url(app_url, "SAMPLETOKEN"),
        "reset_url": email_svc.password_reset_url(app_url, "SAMPLETOKEN"),
        "register_url": email_svc.register_url(app_url, "SAMPLETOKEN"),
        "confirm_url": email_svc.confirm_email_change_url(app_url, "SAMPLETOKEN"),
        "cancel_url": email_svc.cancel_email_change_url(app_url, "SAMPLETOKEN"),
        # share_link_external: the public link, in its canonical path, and the
        # branch that says a password is needed without ever carrying it.
        "link_url": f"{app_url}{_public_link_base_path()}/SAMPLETOKEN",
        "has_password": False,
        # Secrets (v2.24.0). Never content - no template can print it.
        "label": "VPN for project Heron",
        "has_passphrase": False,
        "max_views": 1,
        "view_scope": "per_person",
        "shared_with_group": False,
        "views_left": 0,
        "views_used": 1,
        "viewer": "Grace Hopper",
        "ip": "203.0.113.42",
        "secret_url": f"{app_url}/secrets/SAMPLE",
        # Secret requests.
        "requester_name": "Ada Lovelace",
        "note": "The admin password of the new router, please.",
        "request_url": f"{app_url}/secrets/requests/SAMPLE",
        "outcome": "answered",
        "answered_by": "Grace Hopper",
        "answered_via": "user",
    }
    # lockout / email_change_alert use the token-free forgot-password link.
    if slug in ("lockout_warning", "email_change_alert"):
        base["reset_url"] = f"{app_url}/forgot-password"
    # The secret link carries its token in the FRAGMENT.
    if slug == "secret_link_external":
        base["link_url"] = f"{app_url}{_secret_link_base_path()}#SAMPLETOKEN"
    if slug == "secret_request_external":
        base["link_url"] = f"{app_url}{_request_link_base_path()}#SAMPLETOKEN"
    if slug in ("secret_requested", "secret_request_external", "secret_request_update"):
        base["label"] = "Router admin password"
    # Keys these templates branch on, which other templates use differently.
    if slug == "secret_viewed":
        base["via"] = "email"
        base["viewer"] = "grace@example.com"
    if slug == "secret_ended":
        base["reason"] = "burned"
    return base
