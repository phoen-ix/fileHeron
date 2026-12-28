"""Runtime settings store.

Key/value over MariaDB (`app_settings`) with optional Fernet-at-rest for the
secret keys. Every admin-editable setting that is not a registry tunable lives
here, one key each (`Keys`); the registry tunables (`settings_registry`) store
their overrides in the same table.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import event
from sqlalchemy.orm import Session

from ..models.app_setting import AppSetting
from ..models.audit_log import AuditEventType
from ..models.user import User
from ..utils.crypto import decrypt_setting, encrypt_setting
from ..utils.timeutil import utc_now
from .audit import record_audit_event

logger = logging.getLogger("fileheron.settings")


# Every key this table holds, by feature.
class Keys:
    # Set once, when the first admin is created. Never cleared: it is what
    # keeps the anonymous /setup wizard from re-opening if the instance ever
    # reaches zero enabled admins (audit 2026-07-30).
    SETUP_COMPLETED_AT = "setup.completed_at"
    # When an admin confirmed that a copy of .env is kept apart from the
    # backups (services/backup_status.py). Unset = not confirmed.
    OPS_ENV_COPY_CONFIRMED_AT = "ops.env_copy_confirmed_at"
    API_TOKEN_POLICY_MODE = "api_token.policy_mode"
    API_TOKEN_ALLOWED_USERS = "api_token.allowed_user_ids"  # JSON list[int]
    API_TOKEN_ALLOWED_GROUPS = "api_token.allowed_group_ids"  # JSON list[int]
    PUBLIC_LINK_POLICY_MODE = "public_link.policy_mode"
    PUBLIC_LINK_ALLOWED_USERS = "public_link.allowed_user_ids"  # JSON list[int]
    PUBLIC_LINK_ALLOWED_GROUPS = "public_link.allowed_group_ids"  # JSON list[int]
    # SMTP - admin-editable; password is the only encrypted field.
    SMTP_HOST = "smtp.host"
    SMTP_PORT = "smtp.port"
    SMTP_USER = "smtp.user"
    SMTP_PASSWORD = "smtp.password"  # encrypted at rest
    SMTP_FROM_EMAIL = "smtp.from_email"
    SMTP_FROM_NAME = "smtp.from_name"
    SMTP_TLS_MODE = "smtp.tls_mode"  # 'implicit' | 'starttls' | 'none'
    SMTP_HELO_HOSTNAME = "smtp.helo_hostname"  # EHLO/HELO name; plaintext
    HOME_PAGE_ENABLED = "home_page.enabled"  # boolean: 'true' / 'false'
    # Login-page MOTD banner. When MOTD_ENABLED is true and MOTD_TEXT is
    # non-empty, /api/config-public surfaces both so the anonymous SPA
    # login view renders a notice. Plain text, no Markdown (kept simple
    # to avoid an HTML sanitizer dependency on the login surface).
    MOTD_ENABLED = "motd.enabled"  # boolean
    MOTD_TEXT = "motd.text"  # plaintext, max ~500 chars
    # Admin-editable site URL. When set, overrides the ``APP_URL`` env
    # var for every user-facing URL builder (emails, public links,
    # notification link_url). WebAuthn RP origin + OIDC redirect URI
    # stay on env (security-sensitive). Read via
    # ``services/site.py::get_site_url``.
    SITE_URL = "site.url"
    # Admin-editable site-wide display timezone. IANA name
    # (e.g. "Europe/Vienna"). Default "UTC" when unset. Used by every
    # human-facing timestamp render: SPA via /api/config-public,
    # email templates via the dt_locale Jinja filter. Read via
    # ``services/site.py::get_site_timezone``.
    SITE_TIMEZONE = "site.timezone"
    # 2FA enforcement policy. When neither key is set the env knob
    # `REQUIRE_2FA` is the source of truth.
    TWOFA_REQUIRED_ROLES = "twofa.required_roles"  # JSON list[str]
    TWOFA_REQUIRED_GROUPS = "twofa.required_group_ids"  # JSON list[int]
    # Passkey sign-in (v2.27.0), off by default. While on, anyone may sign in
    # with a passkey alone, AND a passkey counts as 2FA - so a password sign-in
    # by someone with a passkey but no TOTP asks for the passkey. Tied to one
    # switch because that second half locks passkey-only users out of the
    # desktop app, which cannot do WebAuthn. Written by the 2FA policy route.
    PASSKEY_SIGNIN = "auth.passkey_signin"  # boolean
    # When true, ClamAV-detected infections fan out an in-app
    # `file_quarantined` notification to every non-disabled admin in
    # addition to the uploader. Email is not sent - admin plaintext
    # email isn't stored.
    QUARANTINE_NOTIFY_ADMINS = "quarantine.notify_admins"  # boolean: 'true' / 'false'
    # Default state for the per-share "Notify recipient(s)" checkbox on
    # the create-share form. When the sender doesn't override the field,
    # this kv decides whether `share_created` notifications fan out.
    SHARE_NOTIFY_RECIPIENTS_DEFAULT = "share.notify_recipients_default"  # boolean
    # Recipients with no account (v2.21.0), both default OFF. When enabled, a
    # sender who may create public links can address a share to a bare email
    # address, which is mailed the share's public link. `offer_invite` makes
    # the compose form ask whether to also invite that address as a client.
    # Rendered on the Public links admin page (services/external_recipients.py).
    SHARE_EXTERNAL_RECIPIENTS_ENABLED = "share.external_recipients.enabled"  # boolean
    SHARE_EXTERNAL_RECIPIENTS_OFFER_INVITE = "share.external_recipients.offer_invite"  # boolean
    # Secrets (v2.24.0, services/secret.py). Ships OFF. Two policy gates of the
    # policy_gate shape: who may send a secret at all (default everyone - a
    # client can only reach employees they are connected to), and who may send
    # one to an email address or as a link, i.e. out of the organisation
    # (default employees + admins; a client never). Written by the Secrets
    # policy route, never by /settings/advanced.
    SECRETS_ENABLED = "secrets.enabled"  # boolean
    SECRETS_SEND_POLICY_MODE = "secrets.send_policy_mode"
    SECRETS_SEND_ALLOWED_USERS = "secrets.send_allowed_user_ids"  # JSON list[int]
    SECRETS_SEND_ALLOWED_GROUPS = "secrets.send_allowed_group_ids"  # JSON list[int]
    SECRETS_EXTERNAL_POLICY_MODE = "secrets.external_policy_mode"
    SECRETS_EXTERNAL_ALLOWED_USERS = "secrets.external_allowed_user_ids"  # JSON list[int]
    SECRETS_EXTERNAL_ALLOWED_GROUPS = "secrets.external_allowed_group_ids"  # JSON list[int]
    # "lock" (throttle + lock, the public-link pattern) | "burn" (after N wrong
    # passphrases the secret burns for that recipient). A sender may tighten a
    # single secret to "burn"; never loosen it.
    SECRETS_PASSPHRASE_FAILURE_MODE = "secrets.passphrase_failure_mode"
    # Share-approval workflow (v1.24.0). All admin-tunable, read live via
    # services/share_approval.py. The approver set reuses the policy_gate shape
    # (mode + additive user/group allowlist; admin always passes).
    SHARE_APPROVAL_ENABLED = "share_approval.enabled"  # boolean master switch
    SHARE_APPROVAL_APPROVER_MODE = "share_approval.approver_mode"  # admins_only | employees_admins
    SHARE_APPROVAL_APPROVER_USERS = "share_approval.approver_user_ids"  # JSON list[int]
    SHARE_APPROVAL_APPROVER_GROUPS = "share_approval.approver_group_ids"  # JSON list[int]
    SHARE_APPROVAL_SCOPE = "share_approval.scope"  # outbound | all | outbound_to_clients
    SHARE_APPROVAL_EXEMPT_APPROVERS = "share_approval.exempt_approvers"  # boolean (default true)
    SHARE_APPROVAL_ALLOW_CONTENT_REVIEW = "share_approval.allow_content_review"  # boolean (default true)
    # Global on/off for in-browser file preview (v1.23.0). Default true. When
    # false the SPA hides Preview buttons AND the preview endpoints refuse with
    # 403 (server-enforced, not just UI-hidden). See services/preview.py.
    FILE_PREVIEW_ENABLED = "file_preview.enabled"  # boolean: 'true' / 'false'
    # Email-change policy (v1.13.0). All three are admin-tunable and read
    # live; see services/email_change.py.
    #  - verification_mode: how a change is confirmed -
    #      'immediate'   = apply at once, no token (admin-trusted);
    #      'verify_new'  = pending; confirm via the NEW address (default);
    #      'verify_both' = pending; confirm via BOTH old and new addresses.
    #  - self_service: when true, non-admins may change their own email from
    #      the Account page. Off ⇒ admin-only ("deactivate email change for
    #      users"). Default off.
    #  - oidc_mode: what happens to an OIDC binding on email change -
    #      'reset_setpw' = unlink + mail a set-password link (default);
    #      'reset_only'  = unlink only;
    #      'keep'        = leave the binding intact.
    EMAIL_CHANGE_VERIFICATION_MODE = "email_change.verification_mode"
    EMAIL_CHANGE_SELF_SERVICE = "email_change.self_service"  # boolean
    EMAIL_CHANGE_OIDC_MODE = "email_change.oidc_mode"
    # Phase 5 self-update: the full GitHub-compatible releases endpoint a fork
    # operator can repoint at their own repo. Cadence lives in the cron
    # scheduler (`cron.release_check.*`) since v1.28.0; the `updates.check_mode`
    # key that used to hold it was left behind with nothing reading it, and its
    # documentation outlived the code by four releases (audit 2026-07-30).
    UPDATES_API_URL = "updates.api_url"  # plain string
    # Inbound mailbox / IMAP fetch (v1.27.0). Admin-editable; password is the
    # only encrypted field (mirrors SMTP). Read via services/imap_config.py.
    IMAP_ENABLED = "imap.enabled"  # boolean master switch (default false)
    # When true (default), IMAP borrows the SMTP username/password (and host as a
    # default) so the admin doesn't re-enter the outgoing-email login.
    IMAP_USE_SMTP_CREDENTIALS = "imap.use_smtp_credentials"  # boolean
    IMAP_HOST = "imap.host"
    IMAP_PORT = "imap.port"
    IMAP_USER = "imap.user"
    IMAP_PASSWORD = "imap.password"  # encrypted at rest
    IMAP_TLS_MODE = "imap.tls_mode"  # 'implicit' | 'starttls' | 'none'
    IMAP_MAILBOX = "imap.mailbox"  # source folder, default 'INBOX'
    # Opt OUT of TLS certificate verification. Default false = verify. Exists
    # only so an internal server with a self-signed cert is a deliberate,
    # auditable choice rather than the silent default it used to be.
    IMAP_TLS_INSECURE = "imap.tls_insecure"  # boolean, default false
    # What to do with a message on the server after ingest:
    #   'mark_read' (default) | 'untouched' | 'move' | 'delete'
    IMAP_POST_FETCH_ACTION = "imap.post_fetch_action"
    IMAP_MOVE_FOLDER = "imap.move_folder"  # target folder when action='move'
    IMAP_NOTIFY_MODE = "imap.notify_mode"  # 'off' (default) | 'human' | 'all'
    # Only accept mail whose From matches a registered, enabled user. Default
    # true - "no anonymous senders" is the product's stated policy and was
    # documented as implemented while nothing enforced it (audit #2).
    IMAP_REQUIRE_KNOWN_SENDER = "imap.require_known_sender"
    # Cron state (set with actor=None; not user-facing settings).
    IMAP_LAST_POLL_AT = "imap.last_poll_at"
    IMAP_LAST_SUCCESS_AT = "imap.last_success_at"
    IMAP_LAST_UID = "imap.last_uid"
    IMAP_UIDVALIDITY = "imap.uidvalidity"
    # Registry tunable (overlays config.Settings env; see settings_registry).
    IMAP_MESSAGE_RETENTION_DAYS = "retention.inbound_message_days"

    # --- Advanced runtime-tunable knobs (registry-driven, see
    # services/settings_registry.py). Each overlays the matching env
    # default in config.Settings; read live via settings_registry.effective.
    ACCESS_TOKEN_EXPIRE_MINUTES = "auth.access_token_expire_minutes"
    REFRESH_TOKEN_EXPIRE_DAYS = "auth.refresh_token_expire_days"
    SESSION_MAX_AGE_DAYS = "auth.session_max_age_days"
    MAX_ACTIVE_SESSIONS_PER_USER = "auth.max_active_sessions_per_user"
    RATE_LIMIT_LOGIN = "rate_limit.login"
    RATE_LIMIT_REGISTER = "rate_limit.register"
    LOGIN_RATE_WINDOW_SEC = "rate_limit.login_window_sec"
    LOCKOUT_THRESHOLD = "rate_limit.lockout_threshold"
    LOCKOUT_DURATION_MIN = "rate_limit.lockout_duration_min"
    PUBLIC_LINK_PASSWORD_RATE_LIMIT = "public_link.password_rate_limit"
    PUBLIC_LINK_PASSWORD_WINDOW_SEC = "public_link.password_window_sec"
    PUBLIC_LINK_LOCKOUT_SEC = "public_link.lockout_sec"
    # Secrets (v2.24.0) - registry tunables, rendered on the Secrets policy tab.
    SECRETS_MAX_VIEWS = "secrets.max_views"
    SECRETS_MAX_EXPIRY_DAYS = "secrets.max_expiry_days"
    SECRETS_MAX_LIFETIME_DAYS = "secrets.max_lifetime_days"  # 0 = no ceiling
    SECRETS_PASSPHRASE_MAX_FAILURES = "secrets.passphrase_max_failures"
    SECRETS_PASSPHRASE_RATE_LIMIT = "secrets.passphrase_rate_limit"
    SECRETS_PASSPHRASE_WINDOW_SEC = "secrets.passphrase_window_sec"
    SECRETS_PASSPHRASE_LOCKOUT_SEC = "secrets.passphrase_lockout_sec"
    REFRESH_TOKEN_RETENTION_DAYS = "retention.refresh_token_days"
    INVITE_RETENTION_DAYS = "retention.invite_days"
    AUDIT_LOG_RETENTION_DAYS = "retention.audit_log_days"
    DOWNLOAD_LOG_RETENTION_DAYS = "retention.download_log_days"
    EMAIL_LOG_RETENTION_DAYS = "retention.email_log_days"
    LOGIN_ATTEMPT_RETENTION_DAYS = "retention.login_attempt_days"
    WEBHOOK_DELIVERY_RETENTION_DAYS = "retention.webhook_delivery_days"
    NOTIFICATION_READ_RETENTION_DAYS = "retention.notification_read_days"
    QUARANTINE_PURGE_AFTER_DAYS = "retention.quarantine_purge_days"
    ORPHAN_RECLAIM_AFTER_DAYS = "retention.orphan_reclaim_days"
    TUS_UPLOAD_ABANDONED_AFTER_HOURS = "retention.tus_abandoned_hours"
    UPLOAD_STALE_AFTER_HOURS = "retention.upload_stale_hours"
    MAX_DIRECT_UPLOAD_BYTES = "uploads.max_direct_bytes"
    DOWNLOAD_SIGNED_URL_TTL_SEC = "downloads.signed_url_ttl_sec"
    # How long a counted download entitles the SAME user to free ranged
    # continuations of the SAME file. The desktop client can pause a download
    # and resume it the next day, so this is measured in hours and evidenced by
    # a real download_log row - not by the shape of a Range header.
    DOWNLOAD_RESUME_CREDIT_HOURS = "downloads.resume_credit_hours"
    HIBP_ENABLED = "security.hibp_enabled"
    INVITE_TTL_HOURS = "security.invite_ttl_hours"
    LANGUAGE_INFORMAL_DEFAULT = "branding.informal_default"
    CLIENTS_FIND_ALL_STAFF = "sharing.clients_find_all_staff"
    CLIENT_UPLOAD_RETENTION_DAYS = "sharing.client_upload_retention_days"
    SHARE_CREATE_LIMIT = "sharing.create_limit"
    SHARE_CREATE_LIMIT_API_TOKEN = "sharing.create_limit_api_token"
    QUOTA_DEFAULT_CLIENT_GB = "accounts.default_quota_client_gb"
    QUOTA_DEFAULT_EMPLOYEE_GB = "accounts.default_quota_employee_gb"
    QUOTA_DEFAULT_ADMIN_GB = "accounts.default_quota_admin_gb"
    APP_NAME = "branding.app_name"
    # Site branding (v1.31.0): an admin-uploaded logo + where it shows + an
    # optional link. Logo bytes live in the storage backend; these keep the
    # pointer + display surfaces.
    BRANDING_LOGO_LOCATOR = "branding.logo_locator"
    BRANDING_LOGO_FILENAME = "branding.logo_filename"
    BRANDING_LOGO_CONTENT_TYPE = "branding.logo_content_type"
    # Header-sized PNG rendition for the desktop client (Tk PhotoImage needs
    # PNG + can't resize). Generated at upload time from the original.
    BRANDING_LOGO_PNG_LOCATOR = "branding.logo_png_locator"
    BRANDING_SHOW_HEADER = "branding.show_header"  # boolean
    BRANDING_SHOW_LOGIN = "branding.show_login"  # boolean
    BRANDING_SHOW_PUBLIC = "branding.show_public"  # boolean
    BRANDING_SHOW_EMAIL = "branding.show_email"  # boolean
    BRANDING_SHOW_CLIENT = "branding.show_client"  # boolean (desktop client)
    # "powered by file:Heron" at the foot of the pages outsiders see (the public
    # link page and the two public secret pages). On unless an admin turns it
    # off; the instance's own name stands at the top of those pages either way.
    BRANDING_POWERED_BY = "branding.powered_by"  # boolean
    BRANDING_LINK_URL = "branding.link_url"  # optional URL the logo links to
    # Legal pages (v1.31.0): admin-editable Imprint + Privacy, per-locale
    # markdown, each independently enabled. Shown as footer links on every page.
    LEGAL_IMPRINT_ENABLED = "legal.imprint_enabled"  # boolean
    LEGAL_IMPRINT_EN = "legal.imprint_en"  # markdown
    LEGAL_IMPRINT_DE = "legal.imprint_de"  # markdown
    LEGAL_PRIVACY_ENABLED = "legal.privacy_enabled"  # boolean
    LEGAL_PRIVACY_EN = "legal.privacy_en"  # markdown
    LEGAL_PRIVACY_DE = "legal.privacy_de"  # markdown
    # Low-disk degradation. The two thresholds are registry tunables (overlay
    # the config.Settings env defaults); `critical_low` is a plain runtime flag
    # the disk_check cron flips (not a tunable - never user-set).
    STORAGE_LOW_THRESHOLD_PERCENT = "storage.low_threshold_percent"
    STORAGE_LOW_THRESHOLD_BYTES = "storage.low_threshold_bytes"
    STORAGE_CRITICAL_LOW = "storage.critical_low"  # boolean flag, cron-managed
    # Anomaly detection (v1.20.0). Thresholds are registry tunables; enabled is
    # the master switch.
    ANOMALY_ENABLED = "anomaly.enabled"
    ANOMALY_MASS_DOWNLOAD_THRESHOLD = "anomaly.mass_download_threshold"
    ANOMALY_MULTI_NETWORK_THRESHOLD = "anomaly.multi_network_threshold"
    ANOMALY_LOGIN_FAILURE_THRESHOLD = "anomaly.login_failure_threshold"
    # Maintenance mode (v1.34.0). When enabled, NEW file transfers (uploads +
    # downloads, incl. public links / ZIP / preview) are refused with 503 while
    # in-progress ones finish; the rest of the app stays usable. Toggled manually
    # by an admin or automatically by the postpone-update flow. `pending_update`
    # holds the deferred self-update the drain worker fires once transfers drain.
    MAINTENANCE_ENABLED = "maintenance.enabled"  # boolean
    MAINTENANCE_MESSAGE = "maintenance.message"  # optional banner text
    MAINTENANCE_PENDING_UPDATE = "maintenance.pending_update"  # JSON or absent
    # ISO timestamp of the moment a postponed update was handed to the updater.
    # Maintenance stays ON across the hand-off (the image pull is exactly when
    # new transfers must not start), so this is the stamp that lets the drain
    # worker lift it again if the hand-off never produces a new container.
    MAINTENANCE_UPDATE_HANDOFF_AT = "maintenance.update_handoff_at"
    # Registry tunable: how long the postpone flow waits for transfers to drain
    # before applying the update anyway.
    UPDATES_DRAIN_MAX_WAIT_MIN = "updates.drain_max_wait_min"
    # Registry tunables handed to the updater-executor in each job's `options`
    # (the backend cannot see ./backups; the executor applies them). backup_default
    # only pre-checks the Update dialog's box; backup_on_db_change is enforced by
    # the executor itself.
    UPDATES_BACKUP_DEFAULT = "updates.backup_default"
    UPDATES_BACKUP_ON_DB_CHANGE = "updates.backup_on_db_change"
    UPDATES_BACKUP_KEEP = "updates.backup_keep"
    UPDATES_BACKUP_MAX_AGE_DAYS = "updates.backup_max_age_days"
    UPDATES_INFRA_SYNC = "updates.infra_sync"
    # Automatic updates (services/auto_update.py). Written ONLY by the
    # password-gated PUT /api/admin/settings/auto-update - deliberately not
    # registry tunables: /settings/advanced has no step-up, and turning this on
    # removes the password every manual update asks for.
    UPDATES_AUTO_ENABLED = "updates.auto_enabled"
    UPDATES_AUTO_SCOPE = "updates.auto_scope"
    UPDATES_AUTO_MIN_AGE_HOURS = "updates.auto_min_age_hours"
    # Release channel (stable | testing); same route and gate as the three above.
    UPDATES_CHANNEL = "updates.channel"
    # Runtime state, kept out of config backup: a release whose automatic
    # install failed or rolled back, so it is not retried automatically.
    UPDATES_AUTO_SKIP_TAG = "updates.auto_skip_tag"
    # The job a drain hand-off launched ({job_id, target_tag, origin}), so the
    # drain worker can report its outcome once it is terminal.
    MAINTENANCE_HANDOFF_JOB = "maintenance.handoff_job"
    # The job a Rollback launched ({job_id, target_tag}), reported the same way.
    # Its own key: see maintenance.set_rollback_job.
    MAINTENANCE_ROLLBACK_JOB = "maintenance.rollback_job"
    # Encryption at rest of stored files (services/file_encryption.py). Off by
    # default; a policy-route setting, NOT a registry tunable: turning it either
    # way is step-up gated, and /settings/advanced has no step-up.
    STORAGE_ENCRYPT_AT_REST = "storage.encrypt_at_rest"
    # The last encryption backfill run's summary - this instance's history, kept
    # out of config backups.
    STORAGE_ENCRYPT_LAST_RUN = "storage.encrypt_at_rest.last_run"
    # Error alerting (email admins on server errors). Master switch + the HTTP-5xx
    # source toggle + recipient targeting are simple kv; the cooldown + hourly cap
    # are registry tunables (see settings_registry). The worker/cron source has
    # BOTH a global default here and a per-task `cron.<name>.alert_on_failure`
    # override on the Scheduled tasks page: the per-task flag used to be the only
    # control and it defaults OFF, so on an instance where nobody had walked the
    # ~20 tasks and switched each one on, the master switch read "enabled" while
    # every worker failure went unreported - 97 cron failures over 27 days
    # emailed nobody. See services/error_alert.py.
    ERROR_ALERT_ENABLED = "error_alert.enabled"  # boolean master switch (default false)
    ERROR_ALERT_SOURCE_HTTP_5XX = "error_alert.source_http_5xx"  # boolean (default true)
    # boolean (default true) - supplies the default for cron.<name>.alert_on_failure
    ERROR_ALERT_SOURCE_WORKER = "error_alert.source_worker"
    ERROR_ALERT_SOURCE_HTTP_4XX = "error_alert.source_http_4xx"  # boolean (default false) - email captured 4xx too
    ERROR_ALERT_RECIPIENTS_MODE = "error_alert.recipients_mode"  # 'admins' | 'custom' (default 'admins')
    ERROR_ALERT_CUSTOM_RECIPIENTS = "error_alert.custom_recipients"  # CSV of email addresses
    ERROR_ALERT_COOLDOWN_MINUTES = "error_alert.cooldown_minutes"  # registry tunable (int)
    ERROR_ALERT_MAX_PER_HOUR = "error_alert.max_per_hour"  # registry tunable (int)
    # Error LOG (persist to the error_log table + the admin viewer). Decoupled
    # from the alert switch above: logging captures every qualifying error; the
    # cooldown/cap only throttle emails. See services/error_log.py.
    ERROR_LOG_ENABLED = "error_log.enabled"  # boolean (default true) - persist 5xx + cron failures
    ERROR_LOG_CAPTURE_4XX = "error_log.capture_4xx"  # boolean (default false) - also persist allowlisted 4xx
    ERROR_LOG_4XX_CODES = "error_log.http_4xx_codes"  # CSV of HTTP status codes (e.g. "429,409")
    ERROR_LOG_RETENTION_DAYS = "error_log.retention_days"  # registry tunable (int; 0 disables prune)
    PUBLIC_LINK_ATTEMPT_RETENTION_DAYS = "retention.public_link_attempt_days"  # registry tunable
    SECRET_RETENTION_DAYS = "retention.secret_days"  # registry tunable; 0 keeps ended secrets
    ERROR_LOG_SCAN_CAPTURE_PER_MIN = "error_log.scan_capture_per_min"  # registry tunable (int; 4xx capture rate/min)

    # --- Scan guard (v2.10.0) ------------------------------------------------
    # Auto-block sources that scan for secrets/CMS paths. The enforcement
    # counterpart to the error log above: same traffic, but it stops arriving.
    # Ships OFF - the only control here that denies service to a caller.
    SCAN_GUARD_ENABLED = "scan_guard.enabled"  # boolean (default FALSE)
    # Signals. `probe_path` needs no maintained denylist: nginx already routes
    # scanner bait to the backend while serving the SPA 200 for every other
    # unknown page path, so a 4xx on a non-/api/ path IS the bait classification.
    SCAN_GUARD_SIGNAL_PROBE_PATH = "scan_guard.signal_probe_path"  # bool (default true)
    # 404s under /api/. OFF by default: an expired public link 404s, so this can
    # reach a real recipient. Excludes /api/public/* outright and additionally
    # requires path diversity before it fires.
    SCAN_GUARD_SIGNAL_API_404 = "scan_guard.signal_api_404"  # bool (default FALSE)
    # 401/403 - login brute force. OFF by default: account lockout + the per-IP
    # login limiter already cover credential stuffing, and a NAT'd office shares
    # one address. Turning this on is what makes brute force auto-blockable.
    # Counts only a 401/403 whose envelope `code` says a submitted secret was
    # wrong (scan_guard._COUNTABLE_AUTH_CODES) - TOTP_REQUIRED is a 401 on the
    # normal 2FA login and must never count.
    SCAN_GUARD_SIGNAL_AUTH_FAILURE = "scan_guard.signal_auth_failure"  # bool (default FALSE)
    # Pre-threshold watchlist. Holds the PLAINTEXT address of sources currently
    # accruing offences, in Redis, for at most one window - the enforcement
    # counters are keyed on a hash and cannot be read back. Default ON (it is
    # what makes the blocked-sources page show a scan before it becomes a block);
    # turn it off to keep pre-threshold addresses out of Redis entirely.
    SCAN_GUARD_WATCHLIST = "scan_guard.watchlist"  # bool (default true)
    SCAN_GUARD_ESCALATION = "scan_guard.escalation"  # bool (default true)
    # /24 (IPv6 /64) escalation. OFF by default: escalating the reference
    # instance's two hot networks would block 512 addresses to suppress 14
    # observed ones, and a customer's mail-security gateway fetching /d/{token}
    # from many egress IPs in one /24 looks exactly like distributed guessing.
    SCAN_GUARD_NETWORK_ESCALATION = "scan_guard.network_escalation"  # bool (default FALSE)
    SCAN_GUARD_NOTIFY_MODE = "scan_guard.notify_mode"  # off | every_block
    SCAN_GUARD_ALLOWLIST = "scan_guard.allowlist"  # CSV of IPs/CIDRs, never blocked
    SCAN_GUARD_EXTRA_PATHS = "scan_guard.extra_paths"  # CSV of extra bait prefixes
    SCAN_GUARD_IGNORE_PATHS = "scan_guard.ignore_paths"  # CSV of prefixes never counted
    # Registry tunables (int) - see config.Settings for defaults + reasoning.
    SCAN_GUARD_THRESHOLD = "scan_guard.threshold"
    # Credential failures get their OWN threshold. The scan threshold (3) is
    # right for bait paths, which legitimate users never touch, and catastrophic
    # for auth failures, which they generate routinely.
    SCAN_GUARD_AUTH_THRESHOLD = "scan_guard.auth_threshold"
    SCAN_GUARD_WINDOW_SEC = "scan_guard.window_sec"
    SCAN_GUARD_BLOCK_MINUTES = "scan_guard.block_minutes"
    SCAN_GUARD_MAX_BLOCK_MINUTES = "scan_guard.max_block_minutes"
    SCAN_GUARD_MIN_DISTINCT_PATHS = "scan_guard.min_distinct_paths"
    SCAN_GUARD_NETWORK_THRESHOLD = "scan_guard.network_threshold"
    SCAN_GUARD_NETWORK_LOOKBACK_HOURS = "scan_guard.network_lookback_hours"
    SCAN_GUARD_MAX_NEW_BLOCKS_PER_MIN = "scan_guard.max_new_blocks_per_min"
    # IPv6 escalation prefix. v4 is deliberately NOT configurable (/24 is the
    # smallest routable IPv4 unit). Clamped 56-128 - /48 is never offered because
    # at a hosting provider it is tens of thousands of unrelated tenants.
    SCAN_GUARD_NETWORK_PREFIX_V6 = "scan_guard.network_prefix_v6"
    IP_BLOCK_RETENTION_DAYS = "retention.ip_block_days"


# The secrets: `set_value` stores these encrypted and nothing else. Public so a
# config backup decides by the key too, never by a row's `is_encrypted` flag.
ENCRYPTED_KEYS: frozenset[str] = frozenset({Keys.SMTP_PASSWORD, Keys.IMAP_PASSWORD})


# --- the request-scoped read cache -------------------------------------------
#
# A request reads settings one key at a time through dozens of independent
# helpers (`/api/account/me` ~30 SELECTs, `/api/config-public` ~14,
# `/admin/settings/advanced` ~150), each a round trip for a table of ~150 rows.
# A Session that opts in (`enable_request_cache`, called by the request-scoped
# `get_db`) loads the whole table ONCE on its first read and answers every
# `get`/`get_many` from that dict. Workers and scripts never opt in: a
# long-running job that re-reads a switch per object (the encryption backfill,
# the decrypt script's race) must keep seeing the live row.
#
# The cache is valid for one transaction span. `set_value` updates it in
# place; any flush that touches an `AppSetting` row some other way
# (config-backup import adds rows directly), and every commit or rollback,
# drops it, so the next read reloads - one more SELECT, never a stale value
# (audit 2026-11-08).
_CACHE_FLAG = "settings_cache_enabled"
_CACHE_KEY = "settings_cache"


def enable_request_cache(db: Session) -> None:
    """Opt this Session into the one-read cache. Request sessions only."""
    db.info[_CACHE_FLAG] = True


def _cached(db: Session) -> dict[str, tuple[str, bool]] | None:
    """key -> (stored value, is_encrypted) for the whole table, or None when
    this Session has not opted in."""
    if not db.info.get(_CACHE_FLAG):
        return None
    cache = db.info.get(_CACHE_KEY)
    if cache is None:
        cache = {row.key: (row.value, row.is_encrypted) for row in db.query(AppSetting).all()}
        db.info[_CACHE_KEY] = cache
    return cache


def _drop_cache(db: Session) -> None:
    db.info.pop(_CACHE_KEY, None)


@event.listens_for(Session, "after_flush")
def _invalidate_after_flush(session: Session, _ctx) -> None:
    if _CACHE_KEY not in session.info:
        return
    for bucket in (session.new, session.dirty, session.deleted):
        if any(isinstance(obj, AppSetting) for obj in bucket):
            _drop_cache(session)
            return


@event.listens_for(Session, "after_commit")
@event.listens_for(Session, "after_rollback")
def _invalidate_at_transaction_end(session: Session) -> None:
    _drop_cache(session)


def _decode(value: str, is_encrypted: bool, *, where: str) -> str | None:
    if not is_encrypted:
        return value
    try:
        return decrypt_setting(value)
    except Exception:
        # Decryption failure (e.g. JWT_SECRET was rotated without
        # re-encrypting). Treat as missing rather than crashing -
        # the env fallback will kick in. The key stays out of the log: it
        # names a secret (CodeQL py/clear-text-logging-sensitive-data).
        logger.warning("settings.%s: a stored setting failed to decrypt", where)
        return None


def get(db: Session, key: str) -> str | None:
    """Return the stored value for `key`, or None if no override exists.
    Decrypts if the row is marked encrypted."""
    cache = _cached(db)
    if cache is not None:
        hit = cache.get(key)
        return None if hit is None else _decode(hit[0], hit[1], where="get")
    row = db.query(AppSetting).filter(AppSetting.key == key).one_or_none()
    if row is None:
        return None
    return _decode(row.value, row.is_encrypted, where="get")


def get_for_update(db: Session, key: str) -> str | None:
    """Lock `key`'s row (SELECT ... FOR UPDATE) and return its value AS OF THE
    LOCK, for a read-modify-write. Build the write from this value, never from a
    `get` in the same transaction.

    `get` answers from the request cache, loaded when this Session first read
    the table, and a re-selected row already in the identity map keeps its old
    attributes - so after waiting on another writer's lock, `get` still returned
    the value from before that writer committed, and the write erased its change
    (the scan-guard allowlist, audit 2026-12). `populate_existing` takes the
    locked read instead. Under REPEATABLE READ only a locking read sees what
    committed after the transaction's first read, so a later plain SELECT here
    may still answer from before the lock.

    None when no row exists: there is nothing to lock, and the unique key on
    `app_settings.key` (or, on MariaDB, a deadlock on the gap lock) decides a
    concurrent first insert.
    """
    row = db.query(AppSetting).filter(AppSetting.key == key).with_for_update().populate_existing().one_or_none()
    if row is None:
        return None
    return _decode(row.value, row.is_encrypted, where="get_for_update")


def set_value(
    db: Session,
    *,
    key: str,
    value: str | None,
    actor: User | None,
) -> None:
    """Upsert (or delete if `value` is None). Caller commits. The change is
    audited by `audit_settings_change`, which is what carries the request."""
    row = db.query(AppSetting).filter(AppSetting.key == key).one_or_none()
    if value is None:
        if row is not None:
            db.delete(row)
            db.flush()  # the after_flush hook drops the read cache
        return

    encrypted = key in ENCRYPTED_KEYS
    stored = encrypt_setting(value) if encrypted else value
    if row is None:
        row = AppSetting(
            key=key,
            value=stored,
            is_encrypted=encrypted,
            updated_at=utc_now(),
            updated_by_id=actor.id if actor else None,
        )
        db.add(row)
    else:
        row.value = stored
        row.is_encrypted = encrypted
        row.updated_at = utc_now()
        row.updated_by_id = actor.id if actor else None
    db.flush()  # the after_flush hook drops the read cache; the next read reloads once


def audit_settings_change(
    db: Session,
    *,
    actor: User | None,
    changed_keys: Iterable[str],
    request=None,
) -> None:
    """Single audit row covering the entire PUT - captures which keys
    moved without ever logging the values."""
    record_audit_event(
        db,
        event_type=AuditEventType.settings_changed,
        actor_user_id=actor.id if actor else None,
        target_type="settings",
        target_id=None,
        metadata={"keys": sorted(set(changed_keys))},
        request=request,
    )


def get_many(db: Session, *, prefix: str) -> dict[str, str]:
    """Every stored override whose key starts with `prefix`, in ONE query.

    For readers that need a whole group at once. `scan_guard.get_settings` used
    to issue ~20 separate SELECTs, and it runs from the block cache's 15-second
    refresh, on the event loop - twenty round trips every fifteen seconds per
    process, whether or not the feature was even enabled.
    """
    cache = _cached(db)
    if cache is not None:
        pairs = [(k, v, enc) for k, (v, enc) in cache.items() if k.startswith(prefix)]
    else:
        pairs = [
            (row.key, row.value, row.is_encrypted)
            for row in db.query(AppSetting).filter(AppSetting.key.startswith(prefix)).all()
        ]
    out: dict[str, str] = {}
    for key, value, is_encrypted in pairs:
        decoded = _decode(value, is_encrypted, where="get_many")
        if decoded is not None:
            out[key] = decoded
    return out


def parse_bool(raw: str | None, default: bool) -> bool:
    """Accepts the canonical lowercase 'true'/'false' plus the truthy/falsy
    variants admins sometimes type into curl. `default` when missing or
    unparseable. Shared with `settings_registry` so a dict-backed read and a
    DB-backed read can never disagree about what a stored string means."""
    if raw is None:
        return default
    if raw.lower() in ("true", "1", "yes", "on"):
        return True
    if raw.lower() in ("false", "0", "no", "off"):
        return False
    return default


def parse_int(raw: str | None, default: int) -> int:
    """Integer form of `parse_bool`."""
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except TypeError, ValueError:
        return default


def get_bool(db: Session, key: str, default: bool = False) -> bool:
    """Read a boolean kv setting. Returns `default` when the row is missing
    or the value can't be parsed."""
    return parse_bool(get(db, key), default)


def get_int(db: Session, key: str, default: int) -> int:
    """Read an integer kv setting, falling back to `default` when the row
    is missing or the stored value isn't a valid int. Mirrors get_bool."""
    return parse_int(get(db, key), default)
