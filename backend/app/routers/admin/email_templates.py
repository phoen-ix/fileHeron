"""/api/admin/settings/email-templates/* - admin-editable email templates.

Per (slug, locale) Markdown overrides for outbound emails. The built-in
filesystem templates remain the default; an override only takes effect once
saved, and "reset to default" deletes the row. See ``services/email.py`` for the
override-aware render pipeline and ``services/email_placeholders.py`` for the
friendly-token registry.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ... import languages
from ...dependencies import get_current_admin, get_db
from ...middleware.errors import AppError
from ...models.audit_log import AuditEventType
from ...models.email_template_override import EmailTemplateOverride
from ...models.user import Locale, User
from ...schemas.email_templates_settings import (
    EmailTemplateItem,
    EmailTemplateLocale,
    EmailTemplatesListResponse,
    EmailTemplateSummaryItem,
    PlaceholderMeta,
    PreviewEmailTemplateRequest,
    PreviewEmailTemplateResponse,
    TestSendEmailTemplateRequest,
    TestSendEmailTemplateResponse,
    UpdateEmailTemplateRequest,
)
from ...services import email as email_svc
from ...services import email_placeholders as ep
from ...services import phrases
from ...services import site as site_svc
from ...services.audit import record_audit_event
from ...utils.timeutil import utc_now

router = APIRouter(tags=["admin"])

_GROUP_ORDER = ["shares", "secrets", "account", "security", "system"]
_LOCALE_LABELS = {lang.code: lang.name for lang in languages.LANGUAGES.values()}


def _locale_codes() -> list[str]:
    return [loc.value for loc in Locale]


def _assert_slug(slug: str) -> None:
    if not ep.is_editable(slug):
        raise AppError(404, "UNKNOWN_TEMPLATE", "Unknown email template.")


def _assert_locale(locale: str) -> None:
    if locale not in _locale_codes():
        raise AppError(404, "UNKNOWN_LOCALE", "Unsupported locale.")


def _seed_ctx(slug: str) -> dict:
    """Map each placeholder's context key to its friendly token, so rendering the
    built-in template yields the default body/subject with [TOKENS] in place."""
    spec = ep.REGISTRY[slug]
    return {p.context_key: p.token for p in spec.placeholders if p.context_key not in ("app_name", "app_url")}


def _default_subject(slug: str, locale: str) -> str:
    return email_svc.resolve_subject(locale, slug, _seed_ctx(slug), app_name="[APP_NAME]")


def _default_body(slug: str, locale: str) -> str:
    """The built-in plain-text body rendered with friendly tokens, wrapped in
    paragraphs - the editor's starting point when no override exists. (The
    built-in .html.j2 extends the email layout, so it can't seed the editor;
    the plain text gives clean paragraphs the admin can then format.)"""
    try:
        text = email_svc.render(
            locale,
            slug,
            "txt",
            _seed_ctx(slug),
            app_url="[APP_URL]",
            app_name="[APP_NAME]",
        ).strip()
    except Exception:  # seeding is non-critical
        return ""
    if not text:
        return ""
    import html as _html

    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    return "".join("<p>" + _html.escape(p).replace("\n", "<br>") + "</p>" for p in paras)


def _placeholders(slug: str, reader: str) -> list[PlaceholderMeta]:
    return [PlaceholderMeta(**p) for p in ep.placeholders_for_ui(slug, reader)]


def _get_override(db: Session, slug: str, locale: str) -> EmailTemplateOverride | None:
    return db.query(EmailTemplateOverride).filter_by(slug=slug, locale=locale).one_or_none()


def _item(db: Session, slug: str, locale: str, admin: User) -> EmailTemplateItem:
    row = _get_override(db, slug, locale)
    default_subject = _default_subject(slug, locale)
    default_body = _default_body(slug, locale)
    return EmailTemplateItem(
        slug=slug,
        group=ep.REGISTRY[slug].group,
        locale=locale,
        has_override=row is not None,
        subject=(row.subject if (row and row.subject) else default_subject),
        body_html=((row.body_html or "") if row else ""),
        default_subject=default_subject,
        default_body=default_body,
        placeholders=_placeholders(slug, email_svc.reader_locale(db, admin)),
    )


def _validate_content(slug: str, subject: str | None, body: str) -> None:
    """Reject unknown placeholders, a one-time link in the subject (subjects are
    logged and audited unmasked) and missing required auth links. ``body`` is
    HTML; the renderer sanitises it, so there's no parse step to fail."""
    used = ep.tokens_in(body) | ep.tokens_in(subject or "")
    unknown = sorted(used - ep.known_tokens(slug))
    if unknown:
        raise AppError(
            400,
            "UNKNOWN_PLACEHOLDER",
            "The template uses unknown placeholders.",
            details={"unknown": unknown},
        )
    in_subject = sorted(ep.tokens_in(subject) & ep.auth_link_tokens(slug))
    if in_subject:
        raise AppError(
            400,
            "LINK_PLACEHOLDER_IN_SUBJECT",
            "A one-time link cannot go in the subject; put it in the body.",
            details={"placeholders": in_subject},
        )
    missing = sorted(ep.required_tokens(slug) - ep.tokens_in(body))
    if missing:
        raise AppError(
            400,
            "MISSING_REQUIRED_PLACEHOLDER",
            "A required link placeholder is missing from the body.",
            details={"missing": missing},
        )


# ---------------------------------------------------------------------------


@router.get("/settings/email-templates", response_model=EmailTemplatesListResponse)
def list_email_templates(
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EmailTemplatesListResponse:
    codes = _locale_codes()
    reader = email_svc.reader_locale(db, admin)
    overrides = {(o.slug, o.locale) for o in db.query(EmailTemplateOverride.slug, EmailTemplateOverride.locale).all()}
    slugs = sorted(ep.REGISTRY, key=lambda s: (_GROUP_ORDER.index(ep.REGISTRY[s].group), s))
    items = [
        EmailTemplateSummaryItem(
            slug=slug,
            group=ep.REGISTRY[slug].group,
            has_override={c: (slug, c) in overrides for c in codes},
        )
        for slug in slugs
    ]
    return EmailTemplatesListResponse(
        locales=[EmailTemplateLocale(code=c, label=_LOCALE_LABELS.get(c, c.upper())) for c in codes],
        groups=_GROUP_ORDER,
        items=items,
        placeholders={slug: _placeholders(slug, reader) for slug in slugs},
    )


@router.get("/settings/email-templates/{slug}/{locale}", response_model=EmailTemplateItem)
def get_email_template(
    slug: str,
    locale: str,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EmailTemplateItem:
    _assert_slug(slug)
    _assert_locale(locale)
    return _item(db, slug, locale, admin)


@router.put("/settings/email-templates/{slug}/{locale}", response_model=EmailTemplateItem)
def update_email_template(
    slug: str,
    locale: str,
    payload: UpdateEmailTemplateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EmailTemplateItem:
    _assert_slug(slug)
    _assert_locale(locale)
    subject = (payload.subject or "").strip() or None
    _validate_content(slug, subject, payload.body_html)

    row = _get_override(db, slug, locale)
    if row is None:
        row = EmailTemplateOverride(slug=slug, locale=locale)
        db.add(row)
    row.subject = subject
    row.body_html = payload.body_html
    row.body_markdown = ""  # legacy column kept NOT NULL; no longer authored
    row.updated_at = utc_now()
    row.updated_by_id = admin.id
    db.flush()
    record_audit_event(
        db,
        event_type=AuditEventType.email_template_changed,
        actor_user_id=admin.id,
        target_type="settings",
        target_id=f"{slug}:{locale}",
        metadata={"slug": slug, "locale": locale},
        request=request,
    )
    db.commit()
    return _item(db, slug, locale, admin)


@router.delete("/settings/email-templates/{slug}/{locale}", response_model=EmailTemplateItem)
def reset_email_template(
    slug: str,
    locale: str,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EmailTemplateItem:
    _assert_slug(slug)
    _assert_locale(locale)
    row = _get_override(db, slug, locale)
    if row is not None:
        db.delete(row)
        db.flush()
        record_audit_event(
            db,
            event_type=AuditEventType.email_template_reset,
            actor_user_id=admin.id,
            target_type="settings",
            target_id=f"{slug}:{locale}",
            metadata={"slug": slug, "locale": locale},
            request=request,
        )
        db.commit()
    return _item(db, slug, locale, admin)


def _render_draft(db: Session, slug: str, locale: str, subject_raw: str | None, body_html: str) -> tuple[str, str, str]:
    """Validate an unsaved edit and render it with sample data - what Preview
    shows and what Test-send mails. The two routes carried this block twice
    (audit 2026-11-08)."""
    _assert_slug(slug)
    _assert_locale(locale)
    subject = (subject_raw or "").strip() or None
    _validate_content(slug, subject, body_html)
    app_url = site_svc.get_site_url(db)
    ov = SimpleNamespace(subject=subject, body_html=body_html)
    return email_svc.render_override(
        ov,
        slug,
        locale,
        ep.sample_ctx(slug, app_url=app_url),
        app_url=app_url,
        app_name=site_svc.get_app_name(db),
        site_timezone=site_svc.get_site_timezone(db),
    )


@router.post(
    "/settings/email-templates/{slug}/{locale}/preview",
    response_model=PreviewEmailTemplateResponse,
)
def preview_email_template(
    slug: str,
    locale: str,
    payload: PreviewEmailTemplateRequest,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> PreviewEmailTemplateResponse:
    rendered_subject, text, html = _render_draft(db, slug, locale, payload.subject, payload.body_html)
    return PreviewEmailTemplateResponse(subject=rendered_subject, text=text, html=html)


@router.post(
    "/settings/email-templates/{slug}/{locale}/test-send",
    response_model=TestSendEmailTemplateResponse,
)
async def test_send_email_template(
    slug: str,
    locale: str,
    payload: TestSendEmailTemplateRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> TestSendEmailTemplateResponse:
    """Render the (possibly unsaved) edits with sample data and send to the
    requesting admin's own address. Recipient is server-resolved - never client
    supplied - so this can't be used to mail arbitrary people."""
    rendered_subject, text, html = _render_draft(db, slug, locale, payload.subject, payload.body_html)
    cfg = email_svc.resolve_smtp_config(db)
    reader = email_svc.reader_locale(db, admin)
    if not cfg.is_configured:
        return TestSendEmailTemplateResponse(
            ok=False,
            error_class="NotConfigured",
            error_message=phrases.text(reader, "hint.smtp.no_host_templates"),
            sent_to=None,
        )
    try:
        await email_svc.send_resolved(
            to=admin.email,
            subject=rendered_subject,
            text_body=text,
            html_body=html,
            category=slug,
        )
    except Exception as exc:  # surface the SMTP error to the admin
        payload_out = email_svc.smtp_error_payload(exc, code=reader)
        return TestSendEmailTemplateResponse(**payload_out, sent_to=admin.email)
    return TestSendEmailTemplateResponse(ok=True, sent_to=admin.email)
