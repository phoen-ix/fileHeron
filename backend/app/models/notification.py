"""User-facing notifications.

A notification is the durable record that something happened that the
user should know about. Always written, regardless of how (or whether)
the email goes out - the UI bell reads from this table.

`payload_json` is intentionally schemaless: each category defines its
own keys. The renderer in services/notification.py knows how to turn
each category + payload into a UI line.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from ..database import Base
from ..utils.timeutil import utc_now

# BIGINT does not autoincrement under SQLite; fall through to ROWID.
_BigIntPK = BigInteger().with_variant(Integer(), "sqlite")

if TYPE_CHECKING:
    from .user import User


class NotificationCategory(str, enum.Enum):
    share_created = "share_created"
    # Fired when a share's owner adds more files to an already-active share
    # (opt-in per add). Stored as a plain string (non-native enum) → no
    # migration for the new value.
    share_files_added = "share_files_added"
    share_expiring = "share_expiring"
    # Share-approval workflow (v1.24.0). pending_approval → the approvers;
    # approved/rejected → the share's creator. Plain strings → no migration.
    share_pending_approval = "share_pending_approval"
    share_approved = "share_approved"
    share_rejected = "share_rejected"
    public_link_downloaded = "public_link_downloaded"
    account_created = "account_created"
    # Kept for parity with the rest of the categories even though the actual
    # send goes via the direct `services/email.py::send_password_reset_email`
    # rather than `notification.dispatch`. Slug name matches the template
    # file `email/{locale}/reset_password.txt.j2`.
    reset_password = "reset_password"
    login_alert = "login_alert"
    # Security notice: an SSO (OIDC) identity was just linked to this
    # account (auto-linked on first verified-email sign-in). Lets a user
    # spot an unauthorised link. Stored as a plain string (non-native
    # enum) so no migration is needed for the new value.
    oidc_linked = "oidc_linked"
    file_quarantined = "file_quarantined"
    # How a quarantined file ended, told to its uploader: an admin released it
    # (a false positive), or it was purged - by an admin or by the retention
    # task. The uploader used to hear "quarantined" and then nothing. Plain
    # strings (non-native enum, length 40) → no migration.
    file_quarantine_released = "file_quarantine_released"
    file_quarantine_purged = "file_quarantine_purged"
    # Fired when the session cap (MAX_ACTIVE_SESSIONS_PER_USER) signs an
    # older idle session out on a new login - so the eviction isn't silent.
    # Stored as a plain string (non-native enum), so no migration for the
    # new value. Default channel in_app; users can opt into email.
    session_evicted = "session_evicted"
    # Ops alerts (admin-only). Single category, payload.reason discriminates
    # cron_failed / av_unhealthy / smtp_failing / dispatch_failed. In-app
    # only - admins don't have stored plaintext email in this design.
    ops_alert = "ops_alert"
    # Phase 5: fired when the release-check cron (or the on-demand button)
    # detects a new upstream release. Admin-only at the dispatch site;
    # default channel is `both` so admins get the email too without
    # opening the app.
    release_available = "release_available"
    # Inbound mailbox (v1.27.0): a message was fetched into the admin inbox.
    # Admin-only; in-app only (no stored admin plaintext email). The admin
    # `imap.notify_mode` setting gates whether/which messages dispatch this.
    inbound_message = "inbound_message"
    # Server error (email-on-error feature): a 5xx HTTP error or a failed
    # scheduled task. Admin-only; default channel `both` (the cooldown + hourly
    # cap in services/error_alert.py already throttle, so email-by-default is
    # safe). Plain string -> no migration.
    server_error = "server_error"
    # Secrets (v2.24.0). `secret_received` goes to every account person who may
    # read a new secret; `secret_viewed` / `secret_ended` go to its sender, only
    # when they ticked "notify me" (and `secret_ended` always when an admin, not
    # the sender, burned it). The payload carries the label - never the content.
    secret_received = "secret_received"
    secret_viewed = "secret_viewed"
    secret_ended = "secret_ended"
    # Secret requests (v2.24.0). `secret_requested` goes to every account person
    # asked (directly or through a group); `secret_request_update` goes to the
    # requester when the answer arrives or the request expires unanswered
    # (`outcome` picks the sub-template).
    secret_requested = "secret_requested"
    secret_request_update = "secret_request_update"


class LenientEnum(TypeDecorator):
    """A string column holding enum values that LOADS a value this build lacks.

    `SAEnum(native_enum=False)` stores a plain string, which is why a new
    member needs no migration - but it raises LookupError on loading a member
    the running code does not have. A Rollback runs the previous release on
    the same rows, so one notification (or saved preference) of a category
    added since failed every read of that user's rows (audit B8-04). A known
    value loads as the member; an unknown one as its raw string, for readers
    to skip. Writes behave as the non-native enum's did."""

    impl = String
    cache_ok = True

    def __init__(self, enum_class: type[enum.Enum], length: int):
        super().__init__(length)
        self.enum_class = enum_class

    def process_bind_param(self, value, dialect):  # noqa: ARG002 - SQLAlchemy's signature
        return value.value if isinstance(value, enum.Enum) else value

    def process_result_value(self, value, dialect):  # noqa: ARG002 - SQLAlchemy's signature
        if value is None:
            return None
        try:
            return self.enum_class(value)
        except ValueError:
            return value


# Categories only ever dispatched to admins (the dispatch sites filter on
# role). Non-admins must not see preference toggles for them - they'd be inert.
ADMIN_ONLY_CATEGORIES = frozenset(
    {
        NotificationCategory.ops_alert,
        NotificationCategory.release_available,
        NotificationCategory.inbound_message,
        NotificationCategory.server_error,
    }
)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # Bell list (user_id + created_at DESC) + the daily age-out cron.
        Index("ix_notifications_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[NotificationCategory] = mapped_column(
        LenientEnum(NotificationCategory, length=40),
        nullable=False,
        index=True,
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    link_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now, index=True)
    # DEPRECATED: nothing has set it since v1.6.1 retired read/unread (the bell
    # is delete-to-dismiss), and no query filters on it. Only echoed as
    # `NotificationItem.read_at` (null on every row written since) for API
    # compatibility. Kept until a release drops it with a guarded migration.
    read_at: Mapped[datetime | None] = mapped_column(DateTime(), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


def of_a_known_category():
    """The filter every reader of notification rows applies: a row a newer
    release wrote (then rolled back) loads with its raw string category
    (LenientEnum), which the bell's response model and the SSE replay cannot
    name. Skipped rather than failing the whole list or replay (audit B8-04)."""
    return Notification.category.in_(list(NotificationCategory))
