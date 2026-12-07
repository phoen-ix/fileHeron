"""Single import surface for ORM models.

Importing `from app.models import *` in `alembic/env.py` registers every model
on `Base.metadata` so autogenerate (and `Base.metadata.create_all` in tests)
sees the full schema.
"""

from .analytics_snapshot import AnalyticsSnapshot
from .api_token import ApiToken
from .app_setting import AppSetting
from .audit_log import AuditEventType, AuditLog
from .client_employee_connection import ClientEmployeeConnection, ConnectionSource
from .cron_run import CronRun, CronRunStatus
from .download_log import DownloadLog, DownloadVia
from .email_change_token import EmailChangeToken
from .email_log import EmailLog, EmailStatus, EmailVia
from .email_template_override import EmailTemplateOverride
from .email_verify_token import EmailVerifyToken
from .error_log import ErrorLog
from .file import File, FileState
from .group import Group
from .group_member import GroupMember
from .inbound_attachment import AttachmentAVState, InboundAttachment
from .inbound_message import InboundMessage, MessageClass, MessageStatus
from .invite_token import InviteToken
from .ip_block import IpBlock
from .known_device import KnownDevice
from .login_attempt import LoginAttempt, LoginOutcome
from .notification import Notification, NotificationCategory
from .oidc_provider import OIDCPreset, OIDCProvider
from .password_reset_token import PasswordResetToken
from .public_link import PublicLink
from .public_link_attempt import PublicLinkAttempt, PublicLinkAttemptOutcome
from .refresh_token import RefreshToken
from .secret import (
    Secret,
    SecretAccessEvent,
    SecretAccessOutcome,
    SecretGroupMember,
    SecretRecipient,
    SecretRecipientKind,
    SecretState,
    SecretUserState,
    SecretViewScope,
)
from .secret_request import (
    SecretRequest,
    SecretRequestGroupMember,
    SecretRequestState,
    SecretRequestTarget,
)
from .share import Share, ShareKind, ShareState
from .share_external_recipient import ShareExternalRecipient
from .share_recipient import ShareRecipient
from .storage_purge import StoragePurge
from .user import Locale, User, UserRole
from .user_notification_preference import (
    NotificationChannel,
    UserNotificationPreference,
    UserNotificationTopicPreference,
)
from .user_recovery_code import UserRecoveryCode
from .user_totp import UserTOTP
from .user_webauthn_credential import UserWebAuthnCredential
from .webhook import Webhook, WebhookDelivery, WebhookDeliveryStatus

__all__ = [
    "AnalyticsSnapshot",
    "ApiToken",
    "AppSetting",
    "AuditEventType",
    "AuditLog",
    "ClientEmployeeConnection",
    "ConnectionSource",
    "CronRun",
    "CronRunStatus",
    "DownloadLog",
    "DownloadVia",
    "EmailChangeToken",
    "EmailLog",
    "EmailStatus",
    "EmailVia",
    "EmailTemplateOverride",
    "EmailVerifyToken",
    "ErrorLog",
    "File",
    "FileState",
    "Group",
    "GroupMember",
    "AttachmentAVState",
    "InboundAttachment",
    "InboundMessage",
    "MessageClass",
    "MessageStatus",
    "IpBlock",
    "InviteToken",
    "KnownDevice",
    "Locale",
    "LoginAttempt",
    "LoginOutcome",
    "Notification",
    "NotificationCategory",
    "NotificationChannel",
    "OIDCPreset",
    "OIDCProvider",
    "PasswordResetToken",
    "PublicLink",
    "PublicLinkAttempt",
    "PublicLinkAttemptOutcome",
    "RefreshToken",
    "Secret",
    "SecretAccessEvent",
    "SecretAccessOutcome",
    "SecretGroupMember",
    "SecretRecipient",
    "SecretRecipientKind",
    "SecretState",
    "SecretUserState",
    "SecretViewScope",
    "SecretRequest",
    "SecretRequestGroupMember",
    "SecretRequestState",
    "SecretRequestTarget",
    "Share",
    "ShareKind",
    "ShareExternalRecipient",
    "ShareRecipient",
    "StoragePurge",
    "ShareState",
    "User",
    "UserNotificationPreference",
    "UserNotificationTopicPreference",
    "UserRecoveryCode",
    "UserRole",
    "UserTOTP",
    "UserWebAuthnCredential",
    "Webhook",
    "WebhookDelivery",
    "WebhookDeliveryStatus",
]
