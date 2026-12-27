"""First-admin setup wizard (v1.0.0).

Replaces the env-var `ADMIN_BOOTSTRAP_*` bootstrap path with an
anonymous-accessible web wizard at `/setup`. The wizard is open until
the first admin exists, then locks itself.

The env-driven path (`services/admin_bootstrap.py`) is retained as a
fallback for CI / scripting. The wizard runs in addition; whichever
fires first wins (idempotent due to email-uniqueness and the
is_setup_complete check inside the transaction).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

from sqlalchemy.orm import Session

from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType
from ..models.user import Locale, User, UserRole
from ..utils.columns import declared_width
from ..utils.crypto import argon2_hash, constant_time_equals, normalize_email
from ..utils.timeutil import utc_now
from . import quota as quota_svc
from . import settings as settings_svc
from .audit import record_audit_event
from .hibp import assert_password_not_breached

logger = logging.getLogger("fileheron.setup")

_DISPLAY_NAME_MAX = declared_width(User.__table__.c.display_name)


def is_setup_complete(db: Session) -> bool:
    """True once setup has been completed - STICKY, and independent of whether
    an admin currently exists.

    This used to be defined purely as "at least one non-disabled admin exists",
    which made it reversible: any path to zero enabled admins re-opened
    POST /api/setup/admin, and that route is anonymous and mounted ungated
    (main.py). Anyone on the internet could then create themselves an admin on a
    live instance with real data. `update_user`'s last-admin guard is the first
    line of defence, but defining the wizard's availability as the *absence* of
    admins makes any future hole in that guard - or a botched restore, or a
    manual DB edit - an immediate remote-takeover (audit 2026-07-30).
    A one-way flag removes the consequence rather than only narrowing the race.

    The documented recovery for a genuinely lost admin is the CLI escape hatch
    (`docker compose exec backend python scripts/promote_user.py <email>`), which
    requires shell access to the host - the right bar for that operation.

    The admin-exists check is kept as the fallback so instances that completed
    setup before this flag existed are still recognised as complete.
    """
    if settings_svc.get(db, settings_svc.Keys.SETUP_COMPLETED_AT):
        return True
    return db.query(User).filter(User.role == UserRole.admin, User.is_disabled.is_(False)).first() is not None


def mark_setup_complete(db: Session) -> bool:
    """Write the sticky flag; True if this call wrote it. Caller commits.

    Every path that makes the first admin writes it - the wizard,
    ADMIN_BOOTSTRAP_EMAIL (create and promote) and promote_user.py - and the
    startup bootstrap backfills it wherever an admin exists. Only the wizard
    used to, so every other instance kept the reversible fallback above."""
    if settings_svc.get(db, settings_svc.Keys.SETUP_COMPLETED_AT):
        return False
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.SETUP_COMPLETED_AT,
        value=utc_now().isoformat(),
        actor=None,
    )
    return True


def setup_token_required() -> bool:
    from ..config import settings

    return bool(settings.SETUP_TOKEN)


def _check_setup_token(presented: str | None) -> None:
    """Refuse unless the caller holds SETUP_TOKEN, when one is configured.

    Checked before anything else the anonymous route does - hashing, the
    outbound HIBP call - so a stranger racing the operator costs nothing."""
    from ..config import settings

    expected = settings.SETUP_TOKEN
    if expected and not constant_time_equals(presented or "", expected):
        raise AppError(
            403,
            "SETUP_TOKEN_INVALID",
            "This setup link is missing or wrong. Use the /setup?token=... URL "
            "install.sh printed (SETUP_TOKEN in .env).",
        )


async def complete_setup(
    db: Session,
    *,
    email: str,
    password: str,
    display_name: str,
    setup_token: str | None = None,
    locale: str | None = None,
    company_name: str | None = None,
    timezone: str | None = None,
    client_quota_gb: int | None = None,
    features: Iterable[str] = (),
) -> User:
    """Create the first admin via the web wizard. Race-safe via the
    is_setup_complete check + the unique email constraint - second
    submission gets 409.

    `company_name`, `timezone` and `features` are the wizard's first choices
    (`_apply_first_choices`): the name every mail and page carries, the zone
    times are shown in, and which optional features start switched on.

    Caller commits."""
    if is_setup_complete(db):
        raise AppError(409, "SETUP_ALREADY_COMPLETE", "An admin account already exists.")
    _check_setup_token(setup_token)

    em = normalize_email(email)
    if not em:
        raise AppError(400, "INVALID_EMAIL", "Email cannot be empty.")
    if not password or len(password) < 12:
        raise AppError(400, "WEAK_PASSWORD", "Password must be at least 12 characters.")
    if not display_name or not display_name.strip():
        raise AppError(400, "INVALID_DISPLAY_NAME", "Display name is required.")
    # Belt-and-braces: refuse if a user (any role) with this email already
    # exists - the unique constraint would catch it, but we want a clean
    # AppError envelope rather than IntegrityError → 500.
    #
    # BEFORE the HIBP call, not after. `assert_password_not_breached` makes an
    # outbound HTTPS request to api.pwnedpasswords.com, and this route is
    # anonymous, so ordering it first let a caller drive that request with an
    # email that was going to be rejected anyway. Cheap local checks first is
    # also just the right order.
    existing = db.query(User).filter(User.email == em).one_or_none()
    if existing is not None:
        raise AppError(409, "EMAIL_TAKEN", "A user with this email already exists.")

    await assert_password_not_breached(db, password)

    # Off the event loop: this is an `async def`, and a 64 MiB Argon2id hash
    # on the loop froze the single-process backend (audit 2026-11-19).
    password_hash = await asyncio.to_thread(argon2_hash, password)
    user = User(
        email=em,
        password_hash=password_hash,
        display_name=display_name.strip()[:_DISPLAY_NAME_MAX],
        role=UserRole.admin,
        locale=Locale(locale) if locale else Locale.en,
        email_verified=True,
        is_disabled=False,
        quota_bytes=quota_svc.default_for_new_account(db, UserRole.admin),
    )
    db.add(user)
    db.flush()

    # One-way: from here on the wizard stays closed even if every admin is
    # later disabled or deleted.
    mark_setup_complete(db)
    record_audit_event(
        db,
        event_type=AuditEventType.admin_bootstrapped,
        actor_user_id=user.id,
        target_type="user",
        target_id=user.id,
        metadata={"reason": "setup_wizard"},
    )
    _apply_first_choices(
        db,
        admin=user,
        company_name=company_name,
        timezone=timezone,
        client_quota_gb=client_quota_gb,
        features=features,
    )
    logger.warning("setup wizard created admin %s (id=%d)", user.email, user.id)
    return user


# Wizard feature -> the one switch behind it. Everything else about each feature
# keeps its default (approvers: admins; who may send a secret: staff; ...).
FEATURE_SWITCHES: dict[str, str] = {
    "secrets": settings_svc.Keys.SECRETS_ENABLED,
    "external_recipients": settings_svc.Keys.SHARE_EXTERNAL_RECIPIENTS_ENABLED,
    "share_approval": settings_svc.Keys.SHARE_APPROVAL_ENABLED,
    "passkey_signin": settings_svc.Keys.PASSKEY_SIGNIN,
}
_COMPANY_NAME_MAX = 120


def _apply_first_choices(
    db: Session,
    *,
    admin: User,
    company_name: str | None,
    timezone: str | None,
    client_quota_gb: int | None,
    features: Iterable[str],
) -> None:
    """Write what the wizard asked beside the account, as the new admin, and
    leave one settings-change audit row naming the keys (never the values)."""
    written: list[str] = []
    name = (company_name or "").strip()[:_COMPANY_NAME_MAX]
    if name:
        settings_svc.set_value(db, key=settings_svc.Keys.APP_NAME, value=name, actor=admin)
        written.append(settings_svc.Keys.APP_NAME)
    if timezone:
        settings_svc.set_value(db, key=settings_svc.Keys.SITE_TIMEZONE, value=timezone, actor=admin)
        written.append(settings_svc.Keys.SITE_TIMEZONE)
    if client_quota_gb is not None:
        settings_svc.set_value(
            db, key=settings_svc.Keys.QUOTA_DEFAULT_CLIENT_GB, value=str(client_quota_gb), actor=admin
        )
        written.append(settings_svc.Keys.QUOTA_DEFAULT_CLIENT_GB)
    # The request schema admits only the names in FEATURE_SWITCHES (pinned by
    # test_every_offered_feature_has_its_switch_and_its_reader).
    for feature in dict.fromkeys(features):
        key = FEATURE_SWITCHES[feature]
        settings_svc.set_value(db, key=key, value="true", actor=admin)
        written.append(key)
    if written:
        settings_svc.audit_settings_change(db, actor=admin, changed_keys=written)
