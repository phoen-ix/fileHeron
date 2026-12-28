"""Email rendering + sending. Templates live under app/templates/email/{locale}.

Phase 1a: text-only stubs for verify, reset_password, invite.
Phase 6a: HTML variants, locale-aware date formatting, the
`render_email` / `enqueue_email_send` pair the notification dispatcher
calls into, plus a shared `subjects.json` per locale so subject lines
live in i18n alongside the bodies.

Direct senders (verify / reset / invite / lockout) stay synchronous -
the auth flow doesn't depend on a worker being up - but the new
notification flows enqueue via the ARQ `send_email_job` task.
"""

from __future__ import annotations

import html as _htmllib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import nh3
from jinja2 import (
    Environment,
    FileSystemLoader,
    TemplateNotFound,
    pass_context,
    select_autoescape,
)
from sqlalchemy.orm import Session

from .. import languages
from ..config import settings
from ..database import SessionLocal
from ..models.user import Locale
from ..utils.emailing import NOT_CONFIGURED_ERROR_CLASS, NOT_CONFIGURED_MESSAGE, Delivery, SmtpConfig, send_email
from ..version import VERSION
from . import phrases, richtext

DEFAULT_TIMEZONE = "UTC"

logger = logging.getLogger("fileheron.email")

_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "templates" / "email"

# Templates are named `<slug>.<kind>.j2` (e.g. `share_created.html.j2`),
# so the final extension is always `.j2`. `select_autoescape(["html"])`
# keys on the *trailing* extension and would therefore NEVER autoescape -
# leaving user-controlled fields (subject, message, display_name, filename)
# injected raw into HTML mail. Match on the compound `.html.j2` extension
# (and explicitly leave `.txt.j2` un-escaped - plain text needs raw output).
_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_ROOT)),
    autoescape=select_autoescape(
        enabled_extensions=("html.j2",),
        disabled_extensions=("txt.j2",),
        default_for_string=False,
    ),
    keep_trailing_newline=True,
)

# Locale-keyed subject lines. Loaded once at import time for every locale the
# app supports (Locale enum), so adding a locale needs no code change here.
_SUBJECTS: dict[str, dict[str, str]] = {}
# Every place a text may live: each language, and the informal overlay of a
# language that has one (`languages.py`). An overlay holds only what differs.
_MESSAGE_LOCALES = [place for lang in languages.LANGUAGES.values() for place in (lang.code, lang.informal) if place]
for _place in _MESSAGE_LOCALES:
    _path = _TEMPLATE_ROOT / _place / "subjects.json"
    if _path.is_file():
        _SUBJECTS[_place] = json.loads(_path.read_text(encoding="utf-8"))


# The languages themselves (no overlays): what an account's locale may be.
_LOCALE_CODES = set(languages.CODES)


def _resolve_locale(locale: Locale | str) -> str:
    """The message locale to render in: a language, or its informal overlay
    (`de-du`); English for anything else."""
    raw = locale.value if isinstance(locale, Locale) else locale
    return raw if raw in _MESSAGE_LOCALES else languages.BASE


@pass_context
def _format_dt_locale(jctx, value, locale_code: str = "en") -> str:
    """Jinja filter: format a datetime in the recipient's locale, in the
    admin-set site timezone. Reads ``site_timezone`` from the rendering context;
    delegates the actual formatting to ``email_placeholders.format_dt_locale``
    (single source of truth, shared with the override-render path)."""
    from . import email_placeholders as ep

    return ep.format_dt_locale(value, locale_code, jctx.get("site_timezone"))


_env.filters["dt_locale"] = _format_dt_locale


def _format_size_locale(value, locale_code: str = "en") -> str:
    """Jinja filter: a byte count as "38.6 MB" in the reader's number format
    (`email_placeholders.format_size`, shared with the override-render path)."""
    from . import email_placeholders as ep

    return ep.format_size(value, locale_code)


_env.filters["size_locale"] = _format_size_locale
_ALLOWED_TAGS = {
    "p",
    "strong",
    "b",
    "em",
    "i",
    "a",
    "ul",
    "ol",
    "li",
    "blockquote",
    "code",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "br",
    "hr",
}
_ALLOWED_ATTRS = {"a": {"href"}}
_ALLOWED_SCHEMES = {"http", "https", "mailto"}

# Wrap a sanitized HTML fragment in the shared branded layout. The fragment is
# already sanitized → marked safe; the subject is escaped for the <title>.
_LAYOUT_WRAP = _env.from_string(
    "{% extends 'layout.html.j2' %}"
    "{% block subject %}{{ email_subject|e }}{% endblock %}"
    "{% block content %}{{ fragment|safe }}{% endblock %}"
)


def render(
    locale: Locale | str,
    slug: str,
    kind: str,
    ctx: dict,
    *,
    app_url: str | None = None,
    site_timezone: str | None = None,
    app_name: str | None = None,
) -> str:
    """Render a single template. `kind` is 'txt' or 'html'.

    ``app_url``: explicit override from the caller (db-resolved via
    ``services.site.get_site_url``). Falls back to env when not provided.

    ``site_timezone``: db-resolved IANA name (via
    ``services.site.get_site_timezone``). Falls back to UTC when not
    provided - safe default for tests + auth paths that haven't been
    threaded through yet."""
    code = _resolve_locale(locale)
    # The informal overlay, the language, English - the first that has the file.
    template = _env.select_template([f"{place}/{slug}.{kind}.j2" for place in languages.chain(code)])
    return template.render(
        **ctx,
        app_name=app_name or settings.APP_NAME,
        app_url=app_url if app_url is not None else settings.APP_URL,
        # Templates branch and format dates on the LANGUAGE, whichever form of
        # address is read.
        locale=languages.code_of(code),
        site_timezone=site_timezone or DEFAULT_TIMEZONE,
        # The operator's first question about an alert is which release said it.
        app_version=VERSION,
    )


def resolve_subject(locale_code: str, slug: str, ctx: dict, app_name: str | None = None) -> str:
    """Pull the subject line from subjects.json with str.format(**ctx).
    Falls back to EN if missing in the requested locale."""
    template = next(
        (book[slug] for place in languages.chain(locale_code) if slug in (book := _SUBJECTS.get(place) or {})),
        slug,
    )
    values = _MissingIsEmpty({**ctx, "app_name": app_name or settings.APP_NAME})
    try:
        subject = template.format_map(values)
    except IndexError, ValueError:
        return template
    # A field the payload did not carry renders empty rather than sending the
    # template's literal `{braces}`; tidy what that leaves behind. String ops,
    # not a regex: the subject holds user text, and `\s*...\s*$` backtracks
    # quadratically over a long run of spaces (CodeQL py/polynomial-redos).
    tidy = subject.replace(" ()", "").strip()
    for tail in (":", "()"):
        if tidy.endswith(tail):
            tidy = tidy[: -len(tail)].rstrip()
    return tidy


class _MissingIsEmpty(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _sub(text: str, mapping: dict[str, str]) -> str:
    """Single-pass replace of friendly ``[TOKEN]`` occurrences from ``mapping``;
    unknown tokens are left untouched (no cascade - a substituted value can't be
    re-scanned)."""
    from . import email_placeholders as ep

    return ep.TOKEN_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)


def _normalize_text(text: str) -> str:
    """Tidy the plain-text part: collapse 3+ blank lines, single trailing NL."""
    return re.sub(r"\n{3,}", "\n\n", text).rstrip("\n") + "\n"


def sanitize_html(raw_html: str) -> str:
    return nh3.clean(
        raw_html,
        tags=_ALLOWED_TAGS,
        attributes=_ALLOWED_ATTRS,
        url_schemes=_ALLOWED_SCHEMES,
    )


# --- HTML override rendering (ProseMirror editor, v1.50) ---------------------
# The shared sanitiser (services/richtext) keeps only the four alignment classes;
# email clients ignore classes/<style>, so we inline just those four as
# `style="text-align:…"`. Everything else in the layout is already inline-styled.
_ALIGN_INLINE = {
    "text-left": "text-align:left",
    "text-center": "text-align:center",
    "text-right": "text-align:right",
    "text-justify": "text-align:justify",
}


def _inline_alignment(html: str) -> str:
    """Inject inline `text-align` for the four alignment utility classes the
    sanitiser preserves (so alignment survives in Outlook/Gmail)."""
    return re.sub(
        r'class="(text-(?:left|center|right|justify))"',
        lambda m: f'class="{m.group(1)}" style="{_ALIGN_INLINE[m.group(1)]}"',
        html,
    )


def _html_to_text(html: str) -> str:
    """Best-effort plain-text alternative from an HTML body: links become
    ``label (href)``, block tags become line breaks, remaining tags are stripped
    and entities decoded. Token placeholders in hrefs survive for substitution."""
    if not html:
        return ""
    t = re.sub(
        r'(?is)<a\b[^>]*\bhref="([^"]*)"[^>]*>(.*?)</a>',
        lambda m: f"{re.sub(r'<[^>]+>', '', m.group(2)).strip()} ({m.group(1)})",
        html,
    )
    t = re.sub(r"(?i)<br\s*/?>", "\n", t)
    t = re.sub(r"(?i)<li\b[^>]*>", "- ", t)
    t = re.sub(r"(?i)</(p|div|h[1-6]|li|tr|blockquote|ul|ol|pre)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    return _htmllib.unescape(t)


def _wrap_layout(
    fragment: str,
    subject: str,
    locale_code: str,
    app_name: str | None,
    site_timezone: str | None,
    ctx: dict,
) -> str:
    return _LAYOUT_WRAP.render(
        fragment=fragment,
        email_subject=subject,
        app_name=app_name or settings.APP_NAME,
        locale=locale_code,
        site_timezone=site_timezone or DEFAULT_TIMEZONE,
        now=ctx.get("now"),
        # Footer links (present only when render_email injected them).
        manage_subscriptions_url=ctx.get("manage_subscriptions_url"),
        unsubscribe_url=ctx.get("unsubscribe_url"),
        brand_logo_url=ctx.get("brand_logo_url"),
    )


# --- Subscription footer (unsubscribe + manage links) ------------------------


def _is_unsubscribable(category: str | None) -> bool:
    """True only for a category a recipient may opt out of IN ONE TAP, which is
    what both the footer's Unsubscribe link and the `List-Unsubscribe` header
    offer. Auth/transactional slugs (verify, invite, email_change_*, smtp_test)
    aren't in the enum, security categories are locked, and the operational
    alerts are one-click-exempt; all three return False, so those emails get the
    Manage link but no per-type Unsubscribe."""
    if not category:
        return False
    from ..models.notification import NotificationCategory
    from .notification_prefs import LOCKED_CATEGORIES, NO_ONE_CLICK_CATEGORIES

    try:
        cat = NotificationCategory(category)
    except ValueError:
        return False
    return cat not in LOCKED_CATEGORIES and cat not in NO_ONE_CLICK_CATEGORIES


def _formality_of(db: Session | None, user_id: int | None) -> str:
    """The form of address a mail to this account takes (`site.effective_formality`)."""
    from ..models.user import User
    from . import site as site_svc

    stored: str | None = None
    if user_id is not None and db is not None:
        stored = db.query(User.formality).filter(User.id == user_id).scalar()
    return site_svc.effective_formality(db, stored)


def _ops_headline(ctx: dict, code: str) -> str:
    """What an ops alert is about, as a sentence in the reader's language: its
    subject and headline were the reason's internal code ("av_unhealthy"), the
    same in every language (F-007). A reason no phrase knows keeps its code -
    an alarm is never dropped or blurred over a missing line."""
    from .admin_alerts import HEADLINE_VALUES

    reason = ctx.get("reason")
    key = f"ops.{reason}"
    if reason and phrases.has(key):
        values = {name: ctx.get(name) for name in HEADLINE_VALUES}
        values["job_name"] = _task_name(code, values.get("job_name"))
        return phrases.text(code, key, **values)
    return str(reason) if reason else phrases.text(code, "ops.generic")


# How much of a request path a mail's subject carries.
_SUBJECT_PATH_MAX = 80


def _task_name(code: str, task: Any) -> Any:
    """A scheduled task by what it does, with its code name beside it for
    whoever matches the mail to a log line; anything else as it is."""
    if task and phrases.has(f"task.{task}.title"):
        return phrases.text(code, "task.named", title=phrases.recipe(f"task.{task}.title"), name=task)
    return task


def _error_what(ctx: dict, code: str) -> str:
    """What a server-error mail is about, for its subject: it used to be the
    error's code alone ("error (CRON_FAILED)"). Derived here, from the facts
    every sender hands over (the alert pipeline, `scripts/send_ops_alert.py`)."""
    source = ctx.get("source")
    if source in ("ops", "worker"):
        return phrases.text(code, f"error.{source}", job_name=_task_name(code, ctx.get("job_name")))
    status = ctx.get("status_code")
    kind = "client" if isinstance(status, int) and status < 500 else "server"
    path = str(ctx.get("path") or "")[:_SUBJECT_PATH_MAX]
    return phrases.text(code, f"error.{kind}", status_code=status, method=ctx.get("method"), path=path)


def reader_locale(db: Session | None, user) -> str:
    """The message locale an account reads: its language, and for a language
    with two forms of address the one this person or the instance chose."""
    from . import site as site_svc

    code = _resolve_locale(user.locale)
    if code not in languages.LANGUAGES:
        return code
    return languages.message_locale(code, site_svc.effective_formality(db, user.formality))


def _resolve_recipient_user_id(
    recipient_user_id: int | None, recipient_email: str | None, db: Session | None
) -> int | None:
    if recipient_user_id is not None:
        return recipient_user_id
    if not recipient_email:
        return None
    # Exact: the footer embeds THIS user's manage-notifications token, so a
    # collation match on a lookalike recipient would mail it to a stranger.
    from .user_lookup import user_id_by_email

    own = db is None
    sess = db or SessionLocal()
    try:
        return user_id_by_email(sess, recipient_email)
    except Exception:
        logger.exception("recipient lookup failed for footer")
        return None
    finally:
        if own:
            sess.close()


def _subscription_urls(user_id: int, category: str | None, app_url: str | None) -> tuple[str, str | None]:
    """(manage_url, unsubscribe_url|None) for the email footer. The unsubscribe
    URL is only built for an opt-outable category."""
    from . import unsubscribe_token

    base = (app_url if app_url is not None else settings.APP_URL).rstrip("/")
    token = unsubscribe_token.issue(user_id)
    manage = f"{base}/manage-notifications/{token}"
    unsub = f"{manage}?off={category}" if _is_unsubscribable(category) else None
    return manage, unsub


def list_unsubscribe_header(user_id: int, category: str | None, app_url: str | None) -> str | None:
    """RFC 2369/8058 List-Unsubscribe value for an opt-outable category, else
    None: the one-click API endpoint only. A `mailto:` alternative to the From
    address was offered too, and nothing reads such a mail - a client that used
    it told the user they were unsubscribed while the mails kept coming."""
    if not _is_unsubscribable(category):
        return None
    from . import unsubscribe_token

    base = (app_url if app_url is not None else settings.APP_URL).rstrip("/")
    token = unsubscribe_token.issue(user_id)
    return f"<{base}/api/notification-subscriptions/{token}/one-click?category={category}>"


def _brand_logo_url(db: Session | None, app_url: str | None) -> str | None:
    """Absolute URL of the admin logo for the email header, or None when no
    logo is set or the email surface is off. Best-effort - never raises."""
    if db is None:
        return None
    try:
        from . import settings as settings_svc

        if not settings_svc.get_bool(db, settings_svc.Keys.BRANDING_SHOW_EMAIL, default=False):
            return None
        if not settings_svc.get(db, settings_svc.Keys.BRANDING_LOGO_LOCATOR):
            return None
    except Exception:
        return None
    base = (app_url if app_url is not None else settings.APP_URL).rstrip("/")
    return f"{base}/api/branding/logo"


def _append_text_footer(text: str, manage_url: str, unsub_url: str | None, locale_code: str) -> str:
    lines: list[str] = []
    if locale_code == "de":
        lines.append(f"Benachrichtigungen verwalten: {manage_url}")
        if unsub_url:
            lines.append(f"Diese Art E-Mail abbestellen: {unsub_url}")
    else:
        lines.append(f"Manage subscriptions: {manage_url}")
        if unsub_url:
            lines.append(f"Unsubscribe from these emails: {unsub_url}")
    return text.rstrip("\n") + "\n\n-- \n" + "\n".join(lines) + "\n"


def render_override(
    override,
    slug: str,
    locale_code: str,
    ctx: dict,
    *,
    app_url: str | None = None,
    site_timezone: str | None = None,
    app_name: str | None = None,
) -> tuple[str, str, str]:
    """Render an admin override (subject, text, html) from its HTML body.

    Security ordering for the HTML part: URL tokens substituted into hrefs (real
    scheme, canonical auth path) BEFORE sanitize, then nh3 sanitize (shared
    allowlist), then text tokens substituted (HTML-escaped) so no user-controlled
    value can introduce markup, then alignment classes inlined for mail clients.
    The plain-text part is derived from the HTML."""
    from . import email_placeholders as ep

    eff_app_url = app_url if app_url is not None else settings.APP_URL
    eff_app_name = app_name or settings.APP_NAME
    eff_tz = site_timezone or DEFAULT_TIMEZONE
    text_values, html_values = ep.build_substitutions(
        slug,
        ctx,
        locale_code=locale_code,
        app_url=eff_app_url,
        app_name=eff_app_name,
        site_timezone=eff_tz,
    )
    url_toks = ep.url_tokens(slug)

    raw_subject = override.subject or resolve_subject(locale_code, slug, ctx, app_name)
    # A one-time link stays a placeholder in the subject: the editor refuses it
    # there now, and a row saved before that would put a live token into the mail
    # log, audit rows and logs, which keep subjects unmasked.
    auth_links = ep.auth_link_tokens(slug)
    subject = _sub(raw_subject, {t: v for t, v in text_values.items() if t not in auth_links})

    body_html = override.body_html or ""

    # Plain-text alternative, derived from the HTML (links keep their href so
    # token URLs survive), then text tokens substituted.
    text = _normalize_text(_sub(_html_to_text(body_html), text_values))

    frag = _sub(body_html, {t: html_values[t] for t in url_toks if t in html_values})
    frag = richtext.sanitize_html(frag)
    frag = _sub(frag, {t: v for t, v in html_values.items() if t not in url_toks})
    frag = _inline_alignment(frag)
    html_out = _wrap_layout(frag, subject, locale_code, eff_app_name, eff_tz, ctx)
    return subject, text, html_out


def _site_app_name(db: Session | None) -> str | None:
    """The name an admin gave the instance (`services.site.get_app_name`), for a
    caller that passed none. The nine account mails in this module and the
    2FA notice never passed one, so an invitation, a password reset and a
    verification were signed with the built-in product name whatever the
    Branding page said - the first mails a company's client receives
    (promotion analysis, F-018). Opens a short-lived session when ``db`` is
    None; None on any error, which renders the environment's default."""
    from . import site as site_svc

    own = db is None
    try:
        sess = db or SessionLocal()
    except Exception:
        return None
    try:
        return site_svc.get_app_name(sess)
    except Exception:
        logger.exception("could not read the app name for a mail")
        return None
    finally:
        if own:
            sess.close()


def _load_override(slug: str, locale_code: str, db: Session | None = None):
    """Look up an admin override for (slug, locale), falling back to ``en`` like
    the filesystem path. Opens a short-lived session when ``db`` is None. Returns
    None on any error so a lookup failure can never break a send."""
    from . import email_placeholders as ep

    if not ep.is_editable(slug):
        return None
    from ..models.email_template_override import EmailTemplateOverride

    own = db is None
    sess = db or SessionLocal()
    try:
        row = sess.query(EmailTemplateOverride).filter_by(slug=slug, locale=locale_code).one_or_none()
        if row is None and locale_code != "en":
            row = sess.query(EmailTemplateOverride).filter_by(slug=slug, locale="en").one_or_none()
        return row
    except Exception:
        logger.exception("email override lookup failed for %s/%s", slug, locale_code)
        return None
    finally:
        if own:
            sess.close()


def render_email(
    locale: Locale | str,
    slug: str,
    ctx: dict,
    *,
    app_url: str | None = None,
    site_timezone: str | None = None,
    app_name: str | None = None,
    db: Session | None = None,
    recipient_user_id: int | None = None,
    recipient_email: str | None = None,
    category: str | None = None,
) -> tuple[str, str, str | None]:
    """Render (subject, text, html). HTML may be None if no override exists and
    no .html.j2 ships. Consults the admin override table first (per (slug,
    locale)); falls back to the built-in filesystem template when absent.

    ``app_url`` should be the kv-resolved value from
    ``services.site.get_site_url``; ``site_timezone`` from
    ``services.site.get_site_timezone``; ``app_name`` from
    ``services.site.get_app_name``. All default safely when omitted.

    When the recipient is a known user (``recipient_user_id``, or resolvable from
    ``recipient_email``), a Manage-subscriptions footer link is injected into both
    the HTML (via the layout) and the text body; an Unsubscribe link is added too
    when ``category`` is an opt-outable notification category."""
    code = _resolve_locale(locale)
    if app_name is None:
        app_name = _site_app_name(db)

    manage_url: str | None = None
    unsub_url: str | None = None
    uid = _resolve_recipient_user_id(recipient_user_id, recipient_email, db)
    # "Sie" or "du": the recipient's own choice, else the instance's default -
    # which is also what a person without an account is addressed with.
    code = languages.message_locale(code, _formality_of(db, uid)) if code in languages.LANGUAGES else code
    language = languages.code_of(code)
    if uid is not None:
        manage_url, unsub_url = _subscription_urls(uid, category, app_url)
        ctx = {**ctx, "manage_subscriptions_url": manage_url, "unsubscribe_url": unsub_url}

    logo_url = _brand_logo_url(db, app_url)
    if logo_url:
        ctx = {**ctx, "brand_logo_url": logo_url}

    # An admin's own wording of a mail is kept per LANGUAGE and stands for both
    # forms of address.
    override = _load_override(slug, language, db)
    if override is not None:
        # The `en` fallback renders whole in English - subject, layout, footer,
        # dates - not as an English body under the recipient's own subject and
        # footer, which is what a German recipient got.
        code = language = override.locale
    # What the code worded itself (a browser's name, an alert's sentence) is
    # worded here, where the reader's language is finally known.
    ctx = phrases.localize(ctx, code, tz=site_timezone)
    if slug == "ops_alert" and not ctx.get("headline"):
        ctx = {**ctx, "headline": _ops_headline(ctx, code)}
    elif slug == "server_error" and not ctx.get("what"):
        ctx = {**ctx, "what": _error_what(ctx, code)}
    if override is not None:
        subject, text, html = render_override(
            override,
            slug,
            code,
            ctx,
            app_url=app_url,
            site_timezone=site_timezone,
            app_name=app_name,
        )
    else:
        subject = resolve_subject(code, slug, ctx, app_name)
        text = render(code, slug, "txt", ctx, app_url=app_url, site_timezone=site_timezone, app_name=app_name)
        try:
            html = render(code, slug, "html", ctx, app_url=app_url, site_timezone=site_timezone, app_name=app_name)
        except TemplateNotFound:
            html = None
        except Exception:
            # A shipped template that raises must not kill the send - but it must
            # not be SILENT either. This swallow had no log line at all, which is
            # how release_available.html.j2 shipped text-only in both locales for
            # its entire life: it named a block the layout does not define, raised
            # UndefinedError here, and nothing anywhere recorded it.
            logger.exception("html render failed for %s/%s - shipping text-only", code, slug)
            html = None

    if manage_url:
        text = _append_text_footer(text, manage_url, unsub_url, language)
    if html:
        html = _WHITESPACE_ONLY_LINE.sub("", html)
    return subject, text, html


# The layout's optional footer lines and every template's indented block tags
# leave lines holding nothing but indentation. Invisible when rendered, but
# quoted-printable spells each one as a visible `=20` line in the raw mail, which
# reads as rows that rendered empty. Emptying them changes no layout - HTML
# ignores the whitespace, and inside a pre-wrap quote a line of spaces and an
# empty line look the same.
_WHITESPACE_ONLY_LINE = re.compile(r"(?m)^[ \t]+$")


# -------------------------------------------------------------------------
# SMTP config resolution (post-Phase 10 - admin-editable in app_settings,
# falls back to env vars for unmodified deploys).
# -------------------------------------------------------------------------


def resolve_smtp_config(db: Session) -> SmtpConfig:
    """DB-overlay-env: each field comes from `app_settings` if set,
    otherwise the corresponding `settings.SMTP_*` env value.

    `tls_mode` defaults to the legacy port-based heuristic
    (port 465 → implicit, otherwise → starttls) for backwards-
    compat with deploys that had no explicit setting.
    """
    from . import settings as settings_svc

    # One read for the eight keys, not eight: this runs once per dispatched
    # notification and once per direct send, from workers too, where the
    # request cache does not apply (audit 2026-11-08).
    stored = settings_svc.get_many(db, prefix="smtp.")

    def _eff(key: str, env_val: str) -> str:
        v = stored.get(key)
        return v if v is not None else env_val

    port_str = _eff(settings_svc.Keys.SMTP_PORT, str(settings.SMTP_PORT))
    try:
        port = int(port_str)
    except TypeError, ValueError:
        port = settings.SMTP_PORT

    tls_mode = _eff(settings_svc.Keys.SMTP_TLS_MODE, "") or ""
    if tls_mode not in ("implicit", "starttls", "none"):
        tls_mode = "implicit" if port == 465 else "starttls"

    return SmtpConfig(
        host=_eff(settings_svc.Keys.SMTP_HOST, settings.SMTP_HOST),
        port=port,
        user=_eff(settings_svc.Keys.SMTP_USER, settings.SMTP_USER),
        password=_eff(settings_svc.Keys.SMTP_PASSWORD, settings.SMTP_PASSWORD),
        from_email=_eff(settings_svc.Keys.SMTP_FROM_EMAIL, settings.SMTP_FROM_EMAIL),
        from_name=_eff(settings_svc.Keys.SMTP_FROM_NAME, settings.SMTP_FROM_NAME),
        tls_mode=tls_mode,
        helo_hostname=_eff(settings_svc.Keys.SMTP_HELO_HOSTNAME, settings.SMTP_HELO_HOST),
    )


async def send_resolved(
    *,
    to: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    category: str | None = None,
    recipient_user_id: int | None = None,
) -> None:
    """Helper for the direct senders below. Opens its own short-lived
    session, resolves SMTP config from DB-overlay-env, then sends.
    Keeps callers free of DB plumbing for one-off transactional sends.

    When ``category`` is supplied, records the send to the mail log
    (best-effort, masked at rest) and re-raises any send error so the
    auth flow still sees the failure. The recipient user is resolved by
    email lookup so direct sends (reset / invite / lockout) still link to
    a user in the admin 'Emails to this user' panel.

    ``recipient_user_id`` overrides that lookup for the cases where the address
    is deliberately NOT the user's current one - the post-apply notice to the
    OLD address being the whole reason this parameter exists. That row used to
    land with recipient_user_id=NULL, so it appeared under nobody in the admin
    panel (audit 2026-07-30, flow-emailchange-1).

    Two short sessions on purpose - one to read the config, one to log the
    result - rather than one held across `send_email`: the SMTP round trip
    can take seconds (or the full timeout), and a session kept open through it
    pins a pooled DB connection for nothing."""
    db = SessionLocal()
    try:
        cfg = resolve_smtp_config(db)
    finally:
        db.close()

    err: Exception | None = None
    delivery: Delivery | None = None
    try:
        delivery = await send_email(cfg=cfg, to=to, subject=subject, text_body=text_body, html_body=html_body)
    except Exception as exc:  # re-raised below after logging
        err = exc

    if category is not None:
        from ..models.email_log import EmailStatus, EmailVia
        from . import mail_log
        from .user_lookup import user_id_by_email

        smtp_code: int | None
        error_class: str | None
        error_message: str | None
        if delivery is Delivery.not_configured:
            # Production with no mail server: nothing left. The flow that
            # called goes on (an admin is handed the invitation link on screen),
            # and the log no longer calls this mail sent.
            status = EmailStatus.failed
            via = EmailVia.direct
            smtp_code = None
            error_class, error_message = NOT_CONFIGURED_ERROR_CLASS, NOT_CONFIGURED_MESSAGE
        elif err is None:
            status = EmailStatus.sent
            via = EmailVia.dev_fallback if delivery is Delivery.printed else EmailVia.direct
            smtp_code = error_class = error_message = None
        else:
            status = EmailStatus.failed
            via = EmailVia.direct
            code = getattr(err, "code", None)
            smtp_code = code if isinstance(code, int) else None
            error_class = type(err).__name__
            error_message = str(err)
        log_db = SessionLocal()
        try:
            ruid = recipient_user_id
            if ruid is None:
                ruid = user_id_by_email(log_db, to)
            mail_log.record_direct(
                log_db,
                recipient_email=to,
                recipient_user_id=ruid,
                category=category,
                template_slug=category,
                via=via,
                subject=subject,
                text_body=text_body,
                html_body=html_body,
                status=status,
                smtp_code=smtp_code,
                error_class=error_class,
                error_message=error_message,
            )
            log_db.commit()
        except Exception:
            logger.exception("mail_log direct write failed for %s", to)
        finally:
            log_db.close()

    if err is not None:
        raise err


# -------------------------------------------------------------------------
# Test-send (admin diagnostic - synchronous, never queued)
# -------------------------------------------------------------------------


def _smtp_error_hint(exc: Exception) -> str | None:
    """Map a caught SMTP exception to a short, human-readable next step for
    the admin test-send UI. Matches on type-name + SMTP code + lowercased
    message (no aiosmtplib error-class imports) so it stays dependency-light
    and testable. First match wins; never raises (it runs inside the error
    path - a throw would turn a clean diagnostic into a 500)."""
    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        code = None
    text = (str(getattr(exc, "message", "")) + " " + str(exc)).lower()
    name = type(exc).__name__

    # 1. Authentication - check before the relay rule below, since a 535 body
    #    can also contain "access denied".
    if name == "SMTPAuthenticationError" or code == 535 or "5.7.8" in text or "authentication" in text:
        return (
            "SMTP authentication failed (bad username or password). Re-enter "
            "the SMTP user and password; some providers need an "
            "app-specific password."
        )
    # 2. Client / relay refused - today's "554 5.7.1 Client host rejected" case.
    if (
        code == 554
        or "5.7.1" in text
        or "client host rejected" in text
        or "relay access denied" in text
        or "access denied" in text
    ):
        return (
            "The server refused this client. Check the SMTP username and "
            "password and that the server permits this sender to relay "
            "(mynetworks / permit_sasl_authenticated). A correct EHLO/HELO "
            "hostname (the HELO field) often resolves strict-MTA rejections."
        )
    # 3. TLS mismatch - require code is None so a coded 5xx relay/auth reject
    #    can't be misclassified as TLS.
    if name == "SMTPNotSupported" or "starttls" in text or (("tls" in text or "ssl" in text) and code is None):
        return (
            "TLS negotiation failed. The TLS mode likely doesn't match the "
            "port: use 'implicit' for 465, 'starttls' for 587, 'none' only "
            "on a trusted localhost relay."
        )
    # 4. Connection / timeout - last, since some TLS errors subclass these.
    if (
        name in ("SMTPConnectError", "SMTPServerDisconnected", "SMTPTimeoutError", "TimeoutError")
        or isinstance(exc, OSError)
        or "connect" in text
        or "timed out" in text
    ):
        return (
            "Could not reach the SMTP server. Check the host, port, and that "
            "no firewall blocks the outbound connection."
        )
    return None


def smtp_error_payload(exc: Exception) -> dict:
    """Convert any aiosmtplib / OSError exception into the structured
    diagnostic the admin UI renders. Pulls SMTP code if available."""
    out: dict = {
        "ok": False,
        "error_class": type(exc).__name__,
        "error_message": str(exc) or repr(exc),
        "smtp_code": None,
        "hint": _smtp_error_hint(exc),
    }
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        out["smtp_code"] = code
    return out


async def test_send(
    db: Session,
    *,
    to: str,
    override: SmtpConfig | None = None,
    reader=None,
) -> dict:
    """Synchronously attempt one test email through `aiosmtplib`. If
    `override` is supplied (admin testing unsaved values) it's used
    instead of the persisted config. Returns a structured diagnostic
    that the SPA renders inline.

    `reader` is the admin who sends it: the mail is written in their language
    and under the instance's name. It was English for everyone."""
    cfg = override or resolve_smtp_config(db)
    if not cfg.is_configured:
        return {
            "ok": False,
            "error_class": "NotConfigured",
            "error_message": "SMTP host is empty. The dev logs-fallback would be used.",
            "smtp_code": None,
            "hint": None,
        }
    from . import site as site_svc

    ctx = {"now": datetime.now(tz=timezone.utc).replace(microsecond=0)}
    locale_code = reader_locale(db, reader) if reader is not None else languages.BASE
    tz = site_svc.get_site_timezone(db)
    named = {"app_url": site_svc.get_site_url(db), "site_timezone": tz, "app_name": _site_app_name(db)}
    subject = resolve_subject(locale_code, "smtp_test", ctx, named["app_name"])
    text = render(locale_code, "smtp_test", "txt", ctx, **named)
    try:
        html = render(locale_code, "smtp_test", "html", ctx, **named)
    except TemplateNotFound:
        html = None
    except Exception:
        logger.exception("html render failed for smtp_test - shipping text-only")
        html = None
    try:
        await send_email(cfg=cfg, to=to, subject=subject, text_body=text, html_body=html)
    except Exception as exc:  # surface every error to the admin
        _log_test_send(to, subject, text, html, exc=exc)
        return smtp_error_payload(exc)
    _log_test_send(to, subject, text, html, exc=None)
    return {
        "ok": True,
        "error_class": None,
        "error_message": None,
        "smtp_code": None,
        "hint": None,
    }


def _log_test_send(to: str, subject: str, text: str, html: str | None, *, exc: Exception | None) -> None:
    """Best-effort mail-log entry for the admin SMTP test-send (via=test).
    Never alters the diagnostic returned to the admin UI."""
    from ..models.email_log import EmailStatus, EmailVia
    from . import mail_log

    code = getattr(exc, "code", None)
    log_db = SessionLocal()
    try:
        mail_log.record_direct(
            log_db,
            recipient_email=to,
            recipient_user_id=None,
            category="smtp_test",
            template_slug="smtp_test",
            via=EmailVia.test,
            subject=subject,
            text_body=text,
            html_body=html,
            status=EmailStatus.sent if exc is None else EmailStatus.failed,
            smtp_code=code if isinstance(code, int) else None,
            error_class=type(exc).__name__ if exc else None,
            error_message=str(exc) if exc else None,
        )
        log_db.commit()
    except Exception:
        logger.exception("mail_log test write failed for %s", to)
    finally:
        log_db.close()


# -------------------------------------------------------------------------
# Phase 1a-style direct senders (verify / reset / invite / lockout) stay
# in place - they're called from auth flows that should not depend on
# the queue being up. Each opens its own SMTP-config resolution session.
# -------------------------------------------------------------------------


def or_unknown(ctx: dict, field: str) -> dict:
    """A fact the mail has no value for reads "unknown" in the reader's
    language - the code used to fill in the English word, so the German
    template's own never showed (F-011)."""
    if not ctx.get(field):
        phrases.say(ctx, field, "unknown")
    return ctx


def _app_url(explicit: str | None) -> str:
    """Direct-sender helper: explicit kv-resolved value if the caller
    provided one, else env. Direct senders (verify/reset/invite/lockout)
    accept ``app_url`` + ``site_timezone`` so the auth router can pass
    ``site_svc.get_site_url(db)`` / ``site_svc.get_site_timezone(db)``
    without each one re-opening a session."""
    return explicit if explicit is not None else settings.APP_URL


def _site_tz(explicit: str | None) -> str:
    return explicit if explicit is not None else DEFAULT_TIMEZONE


def password_reset_url(base: str, token: str) -> str:
    """The page a reset token is redeemed on - the one path, for the mail and
    for the link an admin is handed (`/api/admin/users/{id}/force-password-reset`).
    The canonical `/reset-password/<token>` form is also what `mail_log` masks."""
    return f"{base}/reset-password/{token}"


def verify_email_url(base: str, token: str) -> str:
    return f"{base}/verify-email/{token}"


def register_url(base: str, token: str) -> str:
    """The invite page - for the mail and for the link an admin copies."""
    return f"{base}/register/{token}"


def confirm_email_change_url(base: str, token: str) -> str:
    """The confirm page of an email change - for the mails and for the links an
    admin is handed out of band."""
    return f"{base}/confirm-email-change/{token}"


def cancel_email_change_url(base: str, token: str) -> str:
    return f"{base}/cancel-email-change/{token}"


async def send_password_reset_email(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    token: str,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {"display_name": display_name, "reset_url": password_reset_url(base, token)}
    subject, body, html = render_email(
        locale,
        "reset_password",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="reset_password",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="reset_password")


async def send_verification_email(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    token: str,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    """Confirm-your-address link.

    The `verify` template, its subject entry, its placeholder spec and its
    mail-log auth-link masking have all existed since Phase 1a - only the
    sender was missing, so POST /api/auth/resend-verification minted a token,
    committed it, stashed it on `request.state` and returned `{"ok": true}`
    without sending anything. A user who clicked "resend" got a success
    response and no email, forever (audit 2026-07-30)."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {"display_name": display_name, "verify_url": verify_email_url(base, token)}
    subject, body, html = render_email(
        locale,
        "verify",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="verify",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="verify")


async def send_invite_email(
    *,
    to: str,
    locale: Locale | str,
    display_name_hint: str,
    inviter_display_name: str,
    token: str,
    expires_at: datetime,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {
        "display_name_hint": display_name_hint,
        "inviter_display_name": inviter_display_name,
        "register_url": register_url(base, token),
        # The fact, for each language to word: the mail said "24 hours" in its
        # text while the validity is the admin's setting.
        "expires_at": expires_at,
    }
    subject, body, html = render_email(
        locale,
        "invite",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="invite",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="invite")


async def send_lockout_warning_email(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    locked_until_iso: str,
    ip_hint: str | None,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = or_unknown(
        {
            "display_name": display_name,
            "locked_until": locked_until_iso,
            "ip_hint": ip_hint,
            "reset_url": f"{base}/forgot-password",
        },
        "ip_hint",
    )
    subject, body, html = render_email(
        locale,
        "lockout_warning",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="lockout_warning",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="lockout_warning")


async def send_password_changed_email(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    ip_hint: str | None,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    """Token-free security notice that the account password was just changed
    (audit L34). Deliberately rendered WITHOUT a recipient/category footer:
    security alerts are not opt-outable, and skipping the footer avoids
    emitting a manage-subscriptions token in a mail that doesn't need one."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = or_unknown(
        {"display_name": display_name, "ip_hint": ip_hint, "reset_url": f"{base}/forgot-password"},
        "ip_hint",
    )
    subject, body, html = render_email(
        locale,
        "password_changed",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="password_changed")


# -------------------------------------------------------------------------
# Email-change senders (v1.13.0). The confirm/verify-old/alert mails carry
# one-time tokens (masked at rest by mail_log via category); the completion
# notice is token-free.
# -------------------------------------------------------------------------


async def send_email_change_confirm(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    token: str,
    new_email: str,
    by_admin: bool = False,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    """Confirm link to the NEW address (verify_new + verify_both modes)."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {
        "display_name": display_name,
        "new_email": new_email,
        "by_admin": by_admin,
        "confirm_url": confirm_email_change_url(base, token),
    }
    subject, body, html = render_email(
        locale,
        "email_change_confirm",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="email_change_confirm",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="email_change_confirm")


async def send_email_change_verify_old(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    confirm_token: str,
    cancel_token: str,
    new_email: str,
    by_admin: bool = False,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
) -> None:
    """Confirm + cancel links to the OLD address (verify_both mode only)."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {
        "display_name": display_name,
        "new_email": new_email,
        "by_admin": by_admin,
        "confirm_url": confirm_email_change_url(base, confirm_token),
        "cancel_url": cancel_email_change_url(base, cancel_token),
    }
    subject, body, html = render_email(
        locale,
        "email_change_verify_old",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="email_change_verify_old",
    )
    await send_resolved(to=to, subject=subject, text_body=body, html_body=html, category="email_change_verify_old")


async def send_email_change_alert(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    new_email: str,
    cancel_token: str | None = None,
    by_admin: bool = False,
    applied: bool = False,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
    user_id: int | None = None,
) -> None:
    """Security notice to the OLD address. When ``applied`` (immediate mode)
    the change is already live, so no cancel link; otherwise (verify_new) a
    cancel link lets the old mailbox kill the pending change."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {
        "display_name": display_name,
        "new_email": new_email,
        "by_admin": by_admin,
        "applied": applied,
        "cancel_url": cancel_email_change_url(base, cancel_token) if cancel_token else None,
        "reset_url": f"{base}/forgot-password",
    }
    subject, body, html = render_email(
        locale,
        "email_change_alert",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="email_change_alert",
    )
    await send_resolved(
        to=to,
        subject=subject,
        text_body=body,
        html_body=html,
        category="email_change_alert",
        recipient_user_id=user_id,
    )


async def send_email_change_completed(
    *,
    to: str,
    locale: Locale | str,
    display_name: str,
    new_email: str,
    oidc_reset: bool = False,
    app_url: str | None = None,
    site_timezone: str | None = None,
    db: Session | None = None,
    user_id: int | None = None,
) -> None:
    """Token-free courtesy notice to the NEW (now current) address."""
    base = _app_url(app_url)
    tz = _site_tz(site_timezone)
    ctx = {
        "display_name": display_name,
        "new_email": new_email,
        "oidc_reset": oidc_reset,
        "login_url": f"{base}/login",
    }
    subject, body, html = render_email(
        locale,
        "email_change_completed",
        ctx,
        app_url=base,
        site_timezone=tz,
        db=db,
        recipient_email=to,
        category="email_change_completed",
    )
    await send_resolved(
        to=to,
        subject=subject,
        text_body=body,
        html_body=html,
        category="email_change_completed",
        recipient_user_id=user_id,
    )
