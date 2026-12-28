"""User model. Core principles:

- Email is stored as plaintext in the indexed unique ``email`` column.
  Always lowercased + stripped on write (see ``utils/crypto.normalize_email``).
  This is the primary lookup key for login + every notification dispatch.
- Role + locale are Python Enums mapped to SQL ENUM columns.
- `oidc_subject` is populated in Phase 7 when the user logs in via OIDC.
- `quota_bytes` NULL means unlimited; admins set it in user-management UI.
- `created_by` records the inviter (NULL for the bootstrapped admin).
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database import Base
from ..utils.timeutil import utc_now

if TYPE_CHECKING:
    from .invite_token import InviteToken
    from .refresh_token import RefreshToken
    from .user_recovery_code import UserRecoveryCode
    from .user_totp import UserTOTP


# An EXACT comparison on MariaDB. The database default, utf8mb4_unicode_ci, is
# case- AND accent-insensitive, so `WHERE email = 'kevin@exämple.com'` found
# `kevin@example.com` - and forgot-password then mailed that account's reset link
# to the address the caller typed, a lookalike domain anyone can register.
# normalize_email already lowercases on write, so binary equality is the
# contract; the variant keeps SQLite (the test harness) on its default, which is
# binary too. Migration 202609240001 applies it to existing databases.
EMAIL_COLUMN_TYPE = String(254).with_variant(String(254, collation="utf8mb4_bin"), "mysql")

# Binary for the same reason, on the SSO side: OIDC Core says `sub` is
# case-sensitive, and under utf8mb4_unicode_ci a sign-in as `Alice` found the
# account linked as `alice`. Migration 202612060001 applies it to existing
# databases. utf8mb4_bin still pads trailing spaces, so `oidc.handle_callback`
# re-checks the subject in Python.
OIDC_SUBJECT_COLUMN_TYPE = String(255).with_variant(String(255, collation="utf8mb4_bin"), "mysql")


class UserRole(str, enum.Enum):
    admin = "admin"
    employee = "employee"
    client = "client"


class Locale(str, enum.Enum):
    de = "de"
    en = "en"


class AdminNavCollapseMode(str, enum.Enum):
    """How the admin sidebar's collapsible categories behave. NULL on the
    column means "system default" (accordion)."""

    expanded = "expanded"
    accordion = "accordion"
    manual = "manual"


class User(Base):
    __tablename__ = "users"
    # The OIDC binding guarantee has lived in the migration since Phase 10
    # (202605020922, uq_users_provider_subject) but was never declared here, so
    # the create_all test database had no uniqueness on the pair at all: a
    # duplicate (provider, subject) passed every test and became a 1062 on the
    # live callback, locking that user out of SSO until someone resolved it by
    # hand (audit 2026-07-30).
    __table_args__ = (UniqueConstraint("oidc_provider_id", "oidc_subject", name="uq_users_provider_subject"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # Email - plaintext, always lowercased + stripped on write. Binary collation
    # on MariaDB: see EMAIL_COLUMN_TYPE.
    email: Mapped[str] = mapped_column(EMAIL_COLUMN_TYPE, unique=True, index=True, nullable=False)

    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)

    role: Mapped[UserRole] = mapped_column(
        SAEnum(UserRole, native_enum=False, length=20), nullable=False, default=UserRole.client
    )
    locale: Mapped[Locale] = mapped_column(
        SAEnum(Locale, native_enum=False, length=2), nullable=False, default=Locale.en
    )
    # How this person is addressed where their language has two forms (German
    # "Sie" / "du"): `formal`, `informal`, or NULL = the instance's default
    # (`languages.py`, `site.effective_formality`). A plain string beside
    # `locale`, not a new locale value: an older release cannot load a locale it
    # does not know, and a Rollback must still be able to read every account.
    formality: Mapped[str | None] = mapped_column(String(8), nullable=True)

    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Phase 1b: per-account lockout. failed_login_count is bumped on each
    # invalid-credentials failure; reaching the threshold sets locked_until.
    failed_login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)
    # Used to dedupe lockout warning emails (6h window).
    lockout_email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    # High-water mark for access-token validity. Logout-others, password change,
    # password reset, email change, admin revoke-all, refresh-reuse detection and
    # config-backup import all funnel through
    # `jwt_session.revoke_all_user_refresh_tokens`, which stamps this - and
    # `resolve_user_from_access_token` refuses any token minted before it.
    #
    # Without it "Session revoked." was only true of the REFRESH token: a stolen
    # access JWT stayed valid for its full TTL (15 min by default, but the TTL is
    # admin-raisable to 24 h) through every one of those actions. The check costs
    # nothing - it reads a column on the User row that is already being SELECTed
    # to test `is_disabled`.
    sessions_invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    # Phase 7: populated when a user logs in via OIDC. Phase 10 makes
    # uniqueness composite with `oidc_provider_id` so two providers can
    # both have an "alice" subject without colliding. Binary on MariaDB: see
    # OIDC_SUBJECT_COLUMN_TYPE.
    oidc_subject: Mapped[str | None] = mapped_column(OIDC_SUBJECT_COLUMN_TYPE, nullable=True)
    # Phase 10: which OIDC provider this user is linked to. NULL = no link.
    # `use_alter`: oidc_providers.created_by_id/updated_by_id point back at
    # users, and without it that cycle makes `sorted_tables` (and alembic's
    # compare_metadata) ignore every FK between the two tables. The migration
    # added this one by ALTER as well.
    oidc_provider_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("oidc_providers.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
        index=True,
    )

    # NULL = unlimited
    quota_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Post-Phase 10: per-user post-login destination. Stores a route
    # name (e.g. "outbox") or NULL to use the system default.
    # Validated against `services/account_prefs.ALLOWED_LANDING_ROUTES`
    # in the PATCH endpoint.
    default_landing_page: Mapped[str | None] = mapped_column(String(40), nullable=True)

    # Per-admin collapsible-sidebar preference. NULL = system default
    # (accordion). Validated against `services/account_prefs.ADMIN_NAV_MODES`
    # in the PATCH endpoint. Only meaningful for admins (only they render the
    # admin sidebar); harmless NULL for everyone else.
    admin_nav_collapse_mode: Mapped[AdminNavCollapseMode | None] = mapped_column(
        SAEnum(AdminNavCollapseMode, native_enum=False, length=20), nullable=True
    )
    # Which sidebar category keys are currently open, synced across devices.
    # NULL = never set (client uses the mode's default). [] = explicit "all
    # collapsed" (distinct from NULL). Mirrors the JSON precedent on
    # `invite_tokens.initial_group_ids`. Validated against
    # `services/account_prefs.ADMIN_NAV_CATEGORIES` in the PATCH endpoint.
    admin_nav_open_categories: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)

    # The inviter. NULL for the bootstrapped admin.
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[User | None] = relationship("User", remote_side="User.id")

    # Backrefs
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(
        "RefreshToken",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="RefreshToken.user_id",
    )
    invites_created: Mapped[list[InviteToken]] = relationship(
        "InviteToken",
        back_populates="created_by",
        foreign_keys="InviteToken.created_by_id",
    )
    totp: Mapped[UserTOTP | None] = relationship(
        "UserTOTP",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )
    recovery_codes: Mapped[list[UserRecoveryCode]] = relationship(
        "UserRecoveryCode",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} role={self.role.value} email={self.email!r}>"
