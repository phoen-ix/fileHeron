"""Append-only audit log. Every privileged or security-relevant action emits
exactly one row via `services/audit.py:record_audit_event(...)`.

The `event_type` column uses a string enum so new event types can be added
without migrating the column type. The `target_*` columns are loose strings
because targets span tables (users, shares, files, public_links, ...).
"""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from ..database import Base
from ..utils.timeutil import utc_now


class AuditEventType(str, enum.Enum):
    # Phase 1a events
    user_registered = "user_registered"
    user_created_by_admin = "user_created_by_admin"          # admin created a user directly (no invite)
    email_verified = "email_verified"
    invite_created = "invite_created"
    invite_consumed = "invite_consumed"
    invite_revoked = "invite_revoked"
    invite_purged = "invite_purged"                          # v1.1.5 cron
    login_success = "login_success"
    login_failure = "login_failure"
    logout = "logout"
    refresh_token_rotated = "refresh_token_rotated"
    refresh_token_reused = "refresh_token_reused"
    password_changed = "password_changed"
    password_reset_requested = "password_reset_requested"
    password_reset_consumed = "password_reset_consumed"
    admin_bootstrapped = "admin_bootstrapped"

    # Reserved for later phases (registered here for Alembic stability)
    totp_enabled = "totp_enabled"                         # Phase 1b
    totp_disabled = "totp_disabled"                        # Phase 1b
    # Passkeys had none of their own and were logged as totp_enabled /
    # totp_disabled ("closest available") for their whole life, so the trail
    # claimed TOTP was toggled whenever a passkey was added or removed.
    webauthn_credential_added = "webauthn_credential_added"
    webauthn_credential_removed = "webauthn_credential_removed"
    recovery_code_used = "recovery_code_used"              # Phase 1b
    account_locked = "account_locked"                      # Phase 1b
    account_unlocked = "account_unlocked"                  # admin "Unlock now"
    session_max_age_reached = "session_max_age_reached"    # refresh refused: signed in too long ago
    file_integrity_failed = "file_integrity_failed"        # encrypted file failed to authenticate
    upload_size_mismatch = "upload_size_mismatch"          # post-finish refused a tus file of the wrong size
    encryption_at_rest_changed = "encryption_at_rest_changed"  # the storage.encrypt_at_rest switch
    file_encryption_deferred = "file_encryption_deferred"  # released as plaintext; the backfill retries
    file_encryption_failed = "file_encryption_failed"      # one backfill attempt failed
    rate_limited = "rate_limited"                          # Phase 1b
    # Re-auth gate refused (services/step_up.py). Deliberately NOT login_failure:
    # these are not logins, and folding them in would pollute the login-failure
    # dashboards and feed anomaly.login_stuffing, which counts distinct emails
    # per IP. No migration - event_type is String(64) with a Python-side enum.
    step_up_failed = "step_up_failed"
    # A mail connection test aimed at a server other than the saved one. Only
    # the foreign-target case is recorded; routine tests against the stored
    # config would bury it. The metadata carries the host, which is the whole
    # forensic point (services/mail_test_gate.py).
    smtp_test_foreign_target = "smtp_test_foreign_target"
    imap_test_foreign_target = "imap_test_foreign_target"
    share_created = "share_created"                        # Phase 3a/4
    share_revoked = "share_revoked"                        # Phase 3a/4
    share_expired = "share_expired"                        # Phase 4
    file_downloaded = "file_downloaded"                    # Phase 3a
    share_downloaded = "share_downloaded"                  # bulk ZIP (v1.17.0)
    webhook_created = "webhook_created"                    # webhooks (v1.19.0)
    webhook_updated = "webhook_updated"                    # webhooks (v1.19.0)
    webhook_deleted = "webhook_deleted"                    # webhooks (v1.19.0)
    anomaly_detected = "anomaly_detected"                  # anomaly detection (v1.20.0)
    file_deleted = "file_deleted"                          # Phase 3a/4
    file_quarantined = "file_quarantined"                  # Phase 5
    # File released to recipients WITHOUT a real AV verdict, because it is
    # larger than clamd can scan (v2.4.0, audit 2026-07-30). The durable record
    # that a scan gap was accepted for this file.
    file_served_unscanned = "file_served_unscanned"        # v2.4.0
    file_quarantine_released = "file_quarantine_released"  # post-Phase 10
    file_quarantine_purged = "file_quarantine_purged"      # post-Phase 10
    quarantine_policy_changed = "quarantine_policy_changed"  # post-Phase 10
    av_reload_triggered = "av_reload_triggered"            # v1.1.6
    public_link_created = "public_link_created"            # Phase 5
    public_link_revoked = "public_link_revoked"            # Phase 5
    public_link_consumed = "public_link_consumed"          # Phase 5
    public_link_previewed = "public_link_previewed"        # anonymous preview served the full bytes
    public_link_updated = "public_link_updated"            # v2.32.0: download limit changed, same URL
    role_changed = "role_changed"                          # Phase 6b
    user_disabled = "user_disabled"                        # Phase 6b
    user_enabled = "user_enabled"                          # admin re-enabled a disabled account
    user_updated = "user_updated"                          # admin edited quota / display name
    user_erased = "user_erased"                            # Phase 6b
    oidc_linked = "oidc_linked"                            # Phase 7
    oidc_unlinked = "oidc_unlinked"                        # Phase 10
    oidc_provider_created = "oidc_provider_created"        # Phase 10
    oidc_provider_updated = "oidc_provider_updated"        # Phase 10
    oidc_provider_deleted = "oidc_provider_deleted"        # Phase 10
    api_token_created = "api_token_created"                # Phase 3a
    api_token_revoked = "api_token_revoked"                # Phase 3a
    api_token_disabled = "api_token_disabled"              # post-Phase 10
    api_token_reactivated = "api_token_reactivated"        # post-Phase 10
    api_token_admin_revoked = "api_token_admin_revoked"    # post-Phase 10
    api_token_admin_created = "api_token_admin_created"    # post-Phase 10
    api_policy_changed = "api_policy_changed"              # post-Phase 10
    public_link_policy_changed = "public_link_policy_changed"  # post-Phase 10
    share_expiry_updated = "share_expiry_updated"            # post-Phase 10
    share_files_added = "share_files_added"                  # v1.12.0 (owner added files to an active share)
    # Share-approval workflow (v1.24.0).
    share_submitted_for_approval = "share_submitted_for_approval"
    share_approved = "share_approved"
    share_rejected = "share_rejected"
    # Files added to an already-approved share carry their own decision - the
    # share itself stays `active` throughout, so these are not share_approved.
    # Scan guard (v2.10.0). `ip_blocked` is written when a block is CREATED, never
    # per blocked request - a blocked source keeps hammering, and one row per hit
    # would make the guard the loudest thing in the audit log.
    ip_blocked = "ip_blocked"
    ip_block_released = "ip_block_released"
    # The allowlist is the admin's escape hatch from a control that denies
    # service, so adding to it is a security decision in its own right and
    # carries the entry in its metadata - not just the settings key.
    ip_allowlisted = "ip_allowlisted"
    ip_allowlist_removed = "ip_allowlist_removed"
    scan_guard_settings_changed = "scan_guard_settings_changed"
    share_files_approved = "share_files_approved"
    share_files_rejected = "share_files_rejected"
    share_resubmitted = "share_resubmitted"
    share_approval_policy_changed = "share_approval_policy_changed"
    share_limit_updated = "share_limit_updated"              # v1.1.0 (per-share download budget)
    refresh_token_evicted = "refresh_token_evicted"          # post-Phase 10 (session cap)
    refresh_token_admin_revoked = "refresh_token_admin_revoked"  # v1.7.0 (admin session revoke)
    smtp_config_changed = "smtp_config_changed"              # post-Phase 10
    imap_config_changed = "imap_config_changed"              # v1.27.0 (inbound mailbox)
    inbound_message_deleted = "inbound_message_deleted"      # admin purged a received mail + its bytes
    home_page_toggled = "home_page_toggled"                  # post-Phase 10
    file_preview_toggled = "file_preview_toggled"            # v1.23.0 (in-browser preview on/off)
    motd_changed = "motd_changed"                            # login-page banner
    branding_changed = "branding_changed"                    # v1.31.0 (logo + surfaces + link)
    legal_changed = "legal_changed"                          # v1.31.0 (imprint / privacy)
    share_defaults_policy_changed = "share_defaults_policy_changed"  # post-Phase 10
    site_url_changed = "site_url_changed"                    # post-Phase 10
    site_timezone_changed = "site_timezone_changed"          # v1.1.3
    twofa_policy_changed = "twofa_policy_changed"            # post-Phase 10
    file_finalized = "file_finalized"                        # post-Phase 10 (was miscategorised as share_created)
    group_created = "group_created"                        # Phase 4
    group_updated = "group_updated"                        # Phase 4
    group_deleted = "group_deleted"                        # Phase 4
    group_member_added = "group_member_added"              # Phase 4
    group_member_removed = "group_member_removed"          # Phase 4
    file_expired = "file_expired"                          # Phase 4
    file_purge_failed = "file_purge_failed"                # bytes left on disk after a failed unlink
    file_scan_failed = "file_scan_failed"                  # an antivirus scan ended without a verdict
    settings_changed = "settings_changed"                  # Phase 9
    # Admin-editable email templates (v1.25.0). slug+locale only - never the body.
    email_template_changed = "email_template_changed"
    email_template_reset = "email_template_reset"
    # Operational audit additions (2026-05-16):
    email_undeliverable = "email_undeliverable"            # SMTP 5xx → audit + admin alert (was silently swallowed)
    cron_failed = "cron_failed"                            # cron_tracker logs the failure to audit + admin alert
    cron_run_triggered = "cron_run_triggered"              # admin ran a cron on demand from /admin/system
    cron_schedule_changed = "cron_schedule_changed"        # v1.28.0 admin edited a cron's schedule
    ops_alert_dispatched = "ops_alert_dispatched"          # per-admin in-app ops notification fired
    # Self-update flow (Phase 4). `update_triggered` and `rollback_triggered`
    # record the admin actor + target tag. The terminal events are written
    # after the backend polls the updater's job to completion.
    update_triggered = "update_triggered"
    update_completed = "update_completed"
    update_failed = "update_failed"
    rollback_triggered = "rollback_triggered"
    rollback_completed = "rollback_completed"
    rollback_failed = "rollback_failed"
    # Phase 5: admin-editable Updates settings (URL + check_mode).
    updates_settings_changed = "updates_settings_changed"
    # Error-alert settings changed (email-on-server-error feature). Records
    # keys/counts only, never the custom recipient addresses.
    error_alert_settings_changed = "error_alert_settings_changed"
    # v1.5.1: cleanup_stale_uploads reaper - an upload abandoned in `uploading`
    # past retention.upload_stale_hours, and the share it left empty.
    file_upload_abandoned = "file_upload_abandoned"
    share_failed = "share_failed"
    email_resent = "email_resent"                          # v1.11.0 (admin resend from mail log)
    # Email change (v1.13.0). `email_change_requested` on a staged pending
    # change; `email_changed` when applied (immediate or on confirm);
    # `email_change_cancelled` on old-email "it wasn't me" / admin revoke /
    # supersede; `email_change_policy_changed` on the settings PUT.
    email_change_requested = "email_change_requested"
    email_changed = "email_changed"
    # A notification preference moved, and through which door (`via`: the
    # account page, a mailed manage link, or the mail client's one-click). There
    # was no record at all, so nobody could tell that a mail link scanner - not
    # the user - had switched two of them off (2026-11-26).
    notification_preference_changed = "notification_preference_changed"
    email_change_cancelled = "email_change_cancelled"
    email_change_policy_changed = "email_change_policy_changed"
    # Configuration backup / restore (v1.33.0). Export records categories +
    # secret mode (never values); import records what it replaced + that all
    # active shares were invalidated.
    config_backup_exported = "config_backup_exported"
    config_backup_imported = "config_backup_imported"
    # Maintenance mode + drain-before-update (v1.34.0).
    maintenance_enabled = "maintenance_enabled"
    maintenance_disabled = "maintenance_disabled"
    update_postponed = "update_postponed"
    update_postpone_cancelled = "update_postpone_cancelled"
    # Automatic updates: the daily cron scheduled a release (actor None).
    update_auto_scheduled = "update_auto_scheduled"
    # Secrets (v2.24.0). Metadata carries ids, counts, limits and modes - never
    # the content, a link token, a passphrase or an email address (a count of
    # addresses only: erasure cannot reach a person with no account).
    secret_created = "secret_created"
    secret_viewed = "secret_viewed"
    secret_burned = "secret_burned"                        # every view used
    secret_expired = "secret_expired"
    secret_revoked = "secret_revoked"                      # burned early by sender/admin/import
    secret_recipient_burned = "secret_recipient_burned"    # too many wrong passphrases
    secret_link_shown = "secret_link_shown"                # the sender copied a link again
    secret_link_replaced = "secret_link_replaced"
    secret_link_removed = "secret_link_removed"
    secret_policy_changed = "secret_policy_changed"
    # Secret requests (v2.24.0) - asking someone for a secret. Same rule: ids
    # and counts, never an address, a token or a passphrase.
    secret_request_created = "secret_request_created"
    secret_request_answered = "secret_request_answered"
    secret_request_cancelled = "secret_request_cancelled"
    secret_request_expired = "secret_request_expired"
    secret_request_link_shown = "secret_request_link_shown"  # the requester copied a link again


# In SQLite, BigInteger PRIMARY KEY does NOT autoincrement - only INTEGER PK
# does (via ROWID alias). Use a type variant so prod gets BIGINT and tests
# (SQLite) get INTEGER which DOES autoincrement.
_BigIntPK = BigInteger().with_variant(Integer(), "sqlite")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(_BigIntPK, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, default=utc_now, index=True)

    actor_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)

    extra: Mapped[dict | None] = mapped_column("metadata_json", JSON, nullable=True)
