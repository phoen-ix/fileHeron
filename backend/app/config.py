"""Pydantic-Settings config - fail-fast on insecure defaults in production.

Environment variables that must be set in production are validated below.
ENVIRONMENT=production additionally forces COOKIE_SECURE=true.
"""

from __future__ import annotations

import os
import re
import sys
import warnings
from typing import ClassVar
from urllib.parse import quote_plus

from pydantic import field_validator
from pydantic_settings import BaseSettings

# clamd clamps MaxFileSize to INT_MAX internally, whatever clamd.conf asks for,
# so this is a hard ceiling on what any verdict can be based on - not a tunable.
CLAMD_MAX_FILE_SIZE = 2147483645

# Floor for AV_MAX_SCAN_BYTES. It is the threshold above which a `clean` verdict
# stops being trusted - it never controls whether a file is SCANNED, so a low
# value cannot disable antivirus. It can still make the `unscanned` badge
# meaningless by applying it to everything, so it is floored at a size no real
# deployment would set deliberately.
AV_MIN_SCAN_BYTES = 1024 * 1024


class Settings(BaseSettings):
    # --- Environment ---------------------------------------------------------
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    APP_URL: str = "http://localhost:8080"
    APP_NAME: str = "fileHeron"

    # --- Database ------------------------------------------------------------
    DB_HOST: str = "localhost"
    DB_PORT: int = 3306
    DB_USER: str = "fileheron_app"
    DB_PASSWORD: str = "change_me_in_production"
    DB_NAME: str = "fileheron"
    # SQLAlchemy connection-pool sizing. Defaults raise SQLAlchemy's own
    # 5+10 to 10+20 so a burst of concurrent share-list / admin requests
    # doesn't churn temp overflow connections. Ensure MariaDB
    # `max_connections` >= app_replicas * (DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW).
    DB_POOL_SIZE: int = 10
    DB_POOL_MAX_OVERFLOW: int = 20
    # How long a request waits for a connection when all are in use, before it
    # is answered `503 SERVER_BUSY`. It was 30: under overload every request
    # hung half a minute and then failed as a 500.
    DB_POOL_TIMEOUT_SEC: int = 5
    # How long a request waits at the door when as many are being handled as
    # the app can serve at once (middleware/admission.py), before it is
    # answered `503 SERVER_BUSY`.
    REQUEST_QUEUE_WAIT_SEC: int = 10

    # --- Redis ---------------------------------------------------------------
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379

    # --- JWT / cookies -------------------------------------------------------
    JWT_SECRET: str = "change-me-in-production-min-32-chars"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # Absolute session lifetime: a session can be refreshed for at most this many
    # days after its sign-in, however active it stays (every refresh used to
    # mint a fresh REFRESH_TOKEN_EXPIRE_DAYS token, so an open tab - whose bell
    # refreshes every 15 minutes - stayed signed in forever). 0 = no limit.
    SESSION_MAX_AGE_DAYS: int = 30
    COOKIE_SECURE: bool = False
    # Per-user concurrent session cap. On login, if the user already has
    # this many active (non-revoked, non-expired) refresh tokens, the
    # oldest is auto-revoked before the new one is created.
    MAX_ACTIVE_SESSIONS_PER_USER: int = 10
    # How long revoked refresh-token rows stick around for forensics
    # before the hourly cleanup hard-deletes them.
    REFRESH_TOKEN_RETENTION_DAYS: int = 30
    # How long pending/expired invite_tokens rows linger before the
    # daily cleanup_pending_invites cron purges them. Consumed invites
    # are kept indefinitely (proof-of-onboarding for the resulting
    # user row). Default 14 days from created_at.
    INVITE_RETENTION_DAYS: int = 14
    # How long an invitation link stays valid. It was a fixed 24 hours, which an
    # invitation sent on a Friday afternoon did not survive.
    INVITE_TTL_HOURS: int = 168
    # Whether people are addressed informally ("du") where their language has
    # two forms and they have not chosen one themselves. Off: "Sie".
    LANGUAGE_INFORMAL_DEFAULT: bool = False
    # Who sees whom, and what a new account starts with. All admin-tunable.
    CLIENTS_FIND_ALL_STAFF: bool = False
    CLIENT_UPLOAD_RETENTION_DAYS: int = 30  # 0 = until someone ends it
    QUOTA_DEFAULT_CLIENT_GB: int = 5  # 0 = unlimited
    QUOTA_DEFAULT_EMPLOYEE_GB: int = 0
    QUOTA_DEFAULT_ADMIN_GB: int = 0
    # New shares per account in 15 minutes; an API token has its own, higher cap.
    SHARE_CREATE_LIMIT: int = 60
    SHARE_CREATE_LIMIT_API_TOKEN: int = 600

    # --- Operational retention (operational audit Wave 3) --------------------
    # The prune_history cron deletes rows older than these windows. Audit log
    # default 365d is conservative; bump for regulated environments. Set any
    # to 0 to disable that table's pruning.
    AUDIT_LOG_RETENTION_DAYS: int = 365
    DOWNLOAD_LOG_RETENTION_DAYS: int = 90
    # Mail log rows carry (masked) email content, so a tighter default than the
    # audit log is appropriate. 0 disables pruning.
    EMAIL_LOG_RETENTION_DAYS: int = 90
    LOGIN_ATTEMPT_RETENTION_DAYS: int = 30
    # Webhook delivery attempt log (v1.19.0). 0 disables pruning.
    WEBHOOK_DELIVERY_RETENTION_DAYS: int = 30
    # In-app notifications: once read, the bell hides them on next load; this
    # is how long a READ notification lingers in the DB before the daily
    # cleanup_read_notifications cron hard-deletes it (not instant - keeps a
    # short read-history window for support/debug). 0 disables the cron.
    NOTIFICATION_READ_RETENTION_DAYS: int = 3
    # The purge_old_quarantine cron unlinks bytes (keeps the file row as a
    # historical marker) when quarantined longer than this. 0 disables.
    QUARANTINE_PURGE_AFTER_DAYS: int = 90
    # The reclaim_orphaned_files cron frees bytes + quota for files whose
    # share has been revoked/deleted longer than this (grace window after a
    # soft revoke). 0 disables auto-reclaim (admins still reclaim manually).
    ORPHAN_RECLAIM_AFTER_DAYS: int = 7
    # Abandoned TUS uploads (no DB row, or row stuck in `uploading` state)
    # older than this get unlinked from /data/uploads.
    TUS_UPLOAD_ABANDONED_AFTER_HOURS: int = 24
    # INACTIVITY, not total duration. A `files` row in `uploading` whose last
    # progress tick (`COALESCE(last_progress_at, created_at)`) is older than
    # this is treated as abandoned: cleanup_stale_uploads reaps the file and
    # flips the now-empty share to `failed`.
    #
    # This read "stuck in `uploading` longer than this" until 2026-08-16, and
    # that is exactly the misreading that killed three live transfers: on the
    # old semantics the knob capped how long an upload was ALLOWED TO TAKE, so
    # 3h reaped every transfer of the 30 GB this product advertises. Raising it
    # is no longer the answer to a slow link - a live upload ticks every
    # `-progress-hooks-interval` (30s) and never ages past this at all.
    UPLOAD_STALE_AFTER_HOURS: int = 3

    # --- Argon2id parameters -------------------------------------------------
    ARGON2_TIME_COST: int = 3
    ARGON2_MEMORY_COST_KIB: int = 65536
    ARGON2_PARALLELISM: int = 2

    # --- Admin bootstrap -----------------------------------------------------
    ADMIN_BOOTSTRAP_EMAIL: str = ""
    ADMIN_BOOTSTRAP_PASSWORD: str = ""
    # One-time secret the /setup wizard demands while no admin exists. The
    # wizard is anonymous and the stack is public from the moment compose comes
    # up, so without it whoever reached a fresh instance first became its admin.
    # install.sh generates it and prints the /setup?token=... URL. Empty keeps
    # the old open wizard (manual installs that set nothing).
    SETUP_TOKEN: str = ""

    # --- Dev test account (consumed by scripts/seed_dev.py + entrypoint) ------
    TEST_ACCOUNT_EMAIL: str = ""
    TEST_ACCOUNT_PASSWORD: str = ""
    TEST_ACCOUNT_DISPLAY_NAME: str = ""

    # --- SMTP ----------------------------------------------------------------
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "noreply@fileheron.local"  # a placeholder: refused at send time
    SMTP_FROM_NAME: str = "fileHeron"
    # EHLO/HELO name announced to the MTA. Empty = the From domain (never the
    # container's socket.getfqdn()). Set to a real, resolvable hostname when a
    # strict MTA rejects with "Client host rejected". Admin-overridable via
    # the smtp.helo_hostname kv key.
    SMTP_HELO_HOST: str = ""

    # --- IMAP (inbound mailbox, v1.27.0) -------------------------------------
    # All admin-overridable via imap.* kv keys; off until imap.enabled is set.
    IMAP_HOST: str = ""
    IMAP_PORT: int = 993
    IMAP_USER: str = ""
    IMAP_PASSWORD: str = ""
    IMAP_TLS_MODE: str = "implicit"  # 'implicit' (993) | 'starttls' (143) | 'none'
    IMAP_MAILBOX: str = "INBOX"
    IMAP_MESSAGE_RETENTION_DAYS: int = 90

    # --- Rate limits ---------------------------------------------------------
    # LOGIN gates /api/auth/login + /login/recovery (services/rate_limit.py).
    # REGISTER gates /register-from-invite, /forgot-password, /verify-email
    # (routers/auth.py). There is no API-wide bearer-rate-limit today; if you
    # add one, model it on `services/rate_limit.py::check_ip_allowed`.
    RATE_LIMIT_LOGIN: int = 10
    RATE_LIMIT_REGISTER: int = 3
    # Login lockout knobs (promoted from rate_limit.py module constants so
    # they're admin-tunable via the settings registry). The per-IP login
    # window, the consecutive-failure threshold that locks an account, and
    # how long that lock lasts.
    LOGIN_RATE_WINDOW_SEC: int = 900  # 15 min
    LOCKOUT_THRESHOLD: int = 5
    LOCKOUT_DURATION_MIN: int = 15

    # --- Phase 3a - upload pipeline ------------------------------------------
    # Shared HMAC secret for tusd ↔ backend (envelope authorisation).
    TUS_HOOK_SECRET: str = "change-me-tus-hook-secret-min-32-chars-_______________"
    # Optional CSV allowlist for the source IP of `/api/internal/tus-hooks`
    # requests (defense-in-depth; HMAC envelope is still required). Leave
    # empty to accept any source. In compose, set to the tusd container's
    # network address (e.g. via `getent hosts tusd`).
    TUS_HOOK_ALLOWED_IPS: str = ""
    # Cap for the direct-upload endpoint. Larger files must use TUS.
    MAX_DIRECT_UPLOAD_BYTES: int = 104857600  # 100 MB
    # TTL of the signed `?dt=` download URL the SPA hands to the browser.
    # Longer = a dropped browser download can be resumed (the native
    # download manager re-requests the SAME url with a Range header) for
    # longer; shorter = a url leaked into a proxy/access log is usable for
    # a smaller window. Admin-tunable via the registry. Default 15 min.
    DOWNLOAD_SIGNED_URL_TTL_SEC: int = 900
    # Window in which a ranged continuation of an already-counted download is
    # served without charging the share's budget again. Long enough for the
    # desktop client's pause/resume; evidenced per (file, user) from
    # download_log, so it grants nothing to a caller who never downloaded.
    DOWNLOAD_RESUME_CREDIT_HOURS: int = 24
    # Maintenance-mode postpone: how long the deferred-update drain worker waits
    # for in-flight transfers to finish before applying the update anyway.
    # Admin-tunable via the registry. Default 30 min.
    UPDATES_DRAIN_MAX_WAIT_MIN: int = 30
    # Self-update: pre-update DB+Redis backup and infra sync (all admin-tunable).
    # BACKUP_DEFAULT pre-checks the Update dialog's box; BACKUP_ON_DB_CHANGE makes
    # the updater back up regardless when the release changes the db service.
    # Pre-update backups beyond KEEP or older than MAX_AGE_DAYS are pruned on the
    # next update (0 = no limit; the newest is always kept). INFRA_SYNC lets an
    # update fast-forward the checkout and recreate changed db/redis/clamav/tusd.
    UPDATES_BACKUP_DEFAULT: bool = True
    UPDATES_BACKUP_ON_DB_CHANGE: bool = True
    UPDATES_BACKUP_KEEP: int = 3
    UPDATES_BACKUP_MAX_AGE_DAYS: int = 30
    UPDATES_INFRA_SYNC: bool = True
    # Automatic updates, off by default. The daily `auto_update` cron installs a
    # newer release by itself when it is within scope (patch = same minor,
    # minor = same major, any) and has been public for MIN_AGE_HOURS. Changed on
    # Status & updates through a password-gated route, never the registry.
    UPDATES_AUTO_ENABLED: bool = False
    UPDATES_AUTO_SCOPE: str = "patch"
    UPDATES_AUTO_MIN_AGE_HOURS: int = 24
    # Release channel: "stable" offers only full releases; "testing" also the
    # pre-releases every tag is published as before the owner promotes it.
    UPDATES_CHANNEL: str = "stable"
    # Where finalized files live + tusd's working dir + AV quarantine.
    # Must all be on the SAME filesystem (atomic os.rename across them).
    STORAGE_ROOT: str = "/data/files"
    TUS_UPLOAD_DIR: str = "/data/uploads"
    QUARANTINE_DIR: str = "/data/quarantine"

    # --- Storage backend (v1.22.0) -------------------------------------------
    # "local" (default - the bind mount above) or "s3" (any S3-compatible store).
    # On s3, uploads stream to the bucket, downloads 307-redirect to a presigned
    # URL, AV scans via clamd INSTREAM, and quarantine moves between key prefixes.
    STORAGE_BACKEND: str = "local"
    S3_ENDPOINT_URL: str = ""  # blank = AWS default; set for MinIO/localstack
    S3_BUCKET: str = ""
    S3_REGION: str = "us-east-1"
    S3_ACCESS_KEY_ID: str = ""  # blank = boto3 default credential chain
    S3_SECRET_ACCESS_KEY: str = ""
    S3_KEY_PREFIX: str = ""  # optional key namespace within the bucket
    # Public path the browser uses to reach tusd (proxied by nginx in prod /
    # Vite in dev). Trailing slash matters for tusd's -base-path.
    TUS_PUBLIC_BASE: str = "/uploads/"
    # Low-disk degradation: when free space on STORAGE_ROOT drops below
    # EITHER threshold, the hourly disk_check cron flips the
    # `storage.critical_low` kv flag + alerts admins, and new uploads are
    # refused with 507. Downloads are unaffected. Both admin-tunable.
    STORAGE_LOW_THRESHOLD_PERCENT: int = 5
    STORAGE_LOW_THRESHOLD_BYTES: int = 10 * 1024**3  # 10 GiB

    # --- Metrics endpoint (Prometheus) ---------------------------------------
    # GET /api/metrics is gated: a request must carry
    # `Authorization: Bearer <METRICS_BEARER_TOKEN>` OR originate from an IP in
    # METRICS_ALLOWED_IPS (comma-separated IPs / CIDRs). With both empty the
    # endpoint is effectively disabled (every request 401s). The rendered text
    # is cached for METRICS_CACHE_TTL_SEC to bound DB load under frequent scrapes.
    METRICS_BEARER_TOKEN: str = ""
    METRICS_ALLOWED_IPS: str = ""
    METRICS_CACHE_TTL_SEC: int = 60

    # --- Health detail -------------------------------------------------------
    # Comma-separated CIDRs whose callers get the full /api/health body.
    # REPLACES the derived own-network /16 (/24 in 192.168/16) - loopback is
    # always trusted - so list the compose network too, or the updater
    # executor's running_version poll gets bare liveness.
    HEALTH_DETAIL_TRUSTED_CIDRS: str = ""
    # Comma-separated CIDRs outgoing webhooks may never reach (utils/net.py
    # own_networks). Empty: in a container, the networks it is attached to and
    # their gateways, from its routing table. A value REPLACES that derivation
    # (a backend on the host network would otherwise count the LAN as its own).
    WEBHOOK_OWN_NETWORK_CIDRS: str = ""

    # --- Phase 6b - 2FA enforcement (env fallback) ----------------------------
    # `none` = optional (default), `admins` = required for admins, `all` = required
    # for every user. Used as the fallback when `app_settings.twofa.required_*`
    # kv keys are unset (admin can override at runtime via /admin/settings/twofa).
    REQUIRE_2FA: str = "none"

    # --- Phase 7 - HIBP ------------------------------------------------------
    # When false, password-breach checks are disabled (air-gapped deploys).
    HIBP_ENABLED: bool = True
    # (OIDC SSO is DB-configured multi-provider - `oidc_providers` table, admin
    # UI /admin/settings/sso - so there are no OIDC env vars beyond the escape
    # hatch below. BACKUP_RESTIC_* are host-side vars read only by
    # scripts/backup.sh, never by the app.)
    #
    # Every outbound OIDC call (discovery, JWKS, and the token exchange) used to
    # pass require_https=False, so an `http://` issuer was accepted. The token
    # exchange POSTs the provider's CLIENT SECRET to the discovery-supplied token
    # endpoint, so a plaintext issuer put that secret on the wire in cleartext on
    # every single login - and a network attacker could also rewrite the
    # discovery document to point the secret-bearing POST wherever they liked
    # (audit 2026-07-30).
    #
    # HTTPS is now required. This opt-out exists only for a self-hosted IdP
    # reachable exclusively over a trusted private network with no TLS; it is
    # unsafe on any other topology and is deliberately env-only (not
    # admin-tunable) so it cannot be flipped from a compromised admin session.
    OIDC_ALLOW_INSECURE_HTTP: bool = False

    # --- Phase 8 - WebAuthn / passkeys ---------------------------------------
    # Relying-Party identifier MUST match the public hostname (no scheme,
    # no port). Platform authenticators (Touch ID, Windows Hello) bind
    # credentials to this string forever - change it and you invalidate
    # every registered credential.
    WEBAUTHN_RP_ID: str = "localhost"
    WEBAUTHN_RP_NAME: str = "fileHeron"
    # Comma-separated list of allowed origins for the WebAuthn flow. Empty
    # falls back to APP_URL.
    WEBAUTHN_ORIGINS: str = ""

    # --- Phase 5 - antivirus + public links ----------------------------------
    # ClamAV daemon endpoint inside the docker network.
    CLAMAV_HOST: str = "clamav"
    CLAMAV_PORT: int = 3310
    # Skip the AV scan entirely (e.g. for tests, CI). When true, every
    # uploaded file is auto-marked `clean` immediately.
    AV_SKIP: bool = False
    # Largest file clamd will actually scan. clamd reports "clean" for a file
    # past its limit (it just stops scanning), so a "clean" verdict above this
    # threshold is not evidence of anything and must not be recorded as one.
    #
    # This is NOT freely configurable upward: clamd stores MaxFileSize in an
    # int and silently clamps it to INT_MAX, so `MaxFileSize 30G` in
    # docker/clamav/clamd.conf really becomes 2147483645 bytes. Its own startup
    # log says so:
    #     Limits: Global size limit set to 32212254720 bytes.   <- MaxScanSize
    #     Limits: File size limit set to 2147483645 bytes.      <- CLAMPED
    # The default below therefore matches clamd's real ceiling, not the
    # configured one. Setting it higher does not make clamd scan more; it just
    # makes fileHeron trust verdicts clamd never produced (audit 2026-07-30,
    # which is the original H3 bug surviving its own fix one order of magnitude
    # up).
    #
    # Files above this are still served, but are recorded with
    # `files.av_unscanned = True` and surfaced as unscanned rather than clean.
    AV_MAX_SCAN_BYTES: int = CLAMD_MAX_FILE_SIZE  # clamd's INT_MAX clamp

    @field_validator("AV_MAX_SCAN_BYTES")
    @classmethod
    def _clamp_av_max_scan_bytes(cls, v: int) -> int:
        """Refuse to trust a verdict clamd cannot produce.

        The default is already correct, but this is an ENV-overridable setting
        and `.env.example` shipped `32212254720` (30 GiB) for four releases -
        copied verbatim by `install.sh` onto every fresh self-host. On those
        deployments a 30 GB upload was recorded `clean` with `av_unscanned =
        False`: no badge in the UI, no `file_served_unscanned` audit row,
        nothing to distinguish it from a file clamd actually read. That is the
        original H3 defect, surviving its own fix one order of magnitude up.

        Clamping here rather than documenting-against it repairs those
        deployments on the next restart without asking the operator to edit
        anything, and makes the misconfiguration unrepresentable rather than
        merely warned about in three places. Raising the value never bought
        coverage anyway: clamd clamps its own MaxFileSize to INT_MAX whatever
        clamd.conf says, so past this point it stops reading and answers OK.
        """
        if v > CLAMD_MAX_FILE_SIZE:
            warnings.warn(
                f"AV_MAX_SCAN_BYTES={v} exceeds what clamd can scan "
                f"({CLAMD_MAX_FILE_SIZE}); clamping. Files above the clamp are "
                "still served, recorded as av_unscanned rather than clean.",
                stacklevel=2,
            )
            return CLAMD_MAX_FILE_SIZE
        if v < AV_MIN_SCAN_BYTES:
            # Floored, not accepted. This value decides which verdicts are
            # trusted, and at 0 - which several other settings here use to mean
            # "unlimited", so it is a natural thing to type - nothing would be.
            # Every upload would be labelled `av_unscanned` and the badge that
            # is supposed to mark the rare unscannable file would appear on all
            # of them, which is the same as marking none of them.
            warnings.warn(
                f"AV_MAX_SCAN_BYTES={v} is below the floor "
                f"({AV_MIN_SCAN_BYTES}); raising it. A value this low would "
                "flag every upload as unscanned, which conveys nothing. Use "
                "AV_SKIP for a deliberate no-antivirus deployment - it is "
                "refused in production on purpose.",
                stacklevel=2,
            )
            return AV_MIN_SCAN_BYTES
        return v

    # Public-link tunables.
    # The SPA's route prefix for public links. A ClassVar, not a setting: the
    # route is fixed in frontend/src/router/index.ts and Vue routes on the
    # browser's own URL, so any other value (even behind a proxy rewrite) only
    # produced dead links. Pinned against the router by test_link_base_paths.py.
    PUBLIC_LINK_BASE_PATH: ClassVar[str] = "/d"
    PUBLIC_LINK_PASSWORD_RATE_LIMIT: int = 10  # max attempts per (link, IP) per window
    PUBLIC_LINK_PASSWORD_WINDOW_SEC: int = 900  # 15 minutes
    PUBLIC_LINK_LOCKOUT_SEC: int = 900  # link locked for 15 min after lockout

    # --- Secrets (v2.24.0) ---------------------------------------------------
    # Defaults for the admin-tunable registry keys (services/settings_registry);
    # the feature itself ships OFF (kv `secrets.enabled`). The link is
    # `{site}{SECRET_LINK_BASE_PATH}#<token>`: the token rides the URL FRAGMENT,
    # which no proxy or access log ever sees, and reaches the API in a POST body.
    # A ClassVar for the same reason as PUBLIC_LINK_BASE_PATH: the SPA route is
    # fixed.
    SECRET_LINK_BASE_PATH: ClassVar[str] = "/s"
    # The answer page of a secret request, `{site}/r#<token>` - same reasoning.
    REQUEST_LINK_BASE_PATH: ClassVar[str] = "/r"
    SECRETS_MAX_VIEWS: int = 100
    SECRETS_MAX_EXPIRY_DAYS: int = 90
    # Ends a secret this long after it was sent even when the sender chose views
    # only. 0 = no ceiling.
    SECRETS_MAX_LIFETIME_DAYS: int = 90
    SECRETS_PASSPHRASE_MAX_FAILURES: int = 10
    SECRETS_PASSPHRASE_RATE_LIMIT: int = 10  # wrong passphrases per (recipient, IP) per window
    SECRETS_PASSPHRASE_WINDOW_SEC: int = 900
    SECRETS_PASSPHRASE_LOCKOUT_SEC: int = 900

    # --- Anomaly detection (v1.20.0, heuristic / GeoIP-free) ------------------
    # Hourly anomaly_check cron; thresholds admin-tunable. Alerts only - these
    # findings never block anyone, and the scan guard's auth-failure signal is a
    # separate middleware control that does not read them. Set
    # ANOMALY_ENABLED=false to disable the cron entirely.
    ANOMALY_ENABLED: bool = True
    ANOMALY_MASS_DOWNLOAD_THRESHOLD: int = 100  # downloads / user / 15 min
    ANOMALY_MULTI_NETWORK_THRESHOLD: int = 4  # distinct networks / user / 30 min
    ANOMALY_LOGIN_FAILURE_THRESHOLD: int = 50  # failed logins / IP / 15 min

    # --- Error alerting (email admins on server errors) ----------------------
    # Off by default; admins enable + tune on /admin/settings/error-alerts. The
    # cooldown dedups identical errors per signature; the hourly cap bounds a
    # burst regardless of signature. Both are registry tunables (admin-editable).
    ERROR_ALERT_COOLDOWN_MINUTES: int = 15  # suppress an identical error this long
    ERROR_ALERT_MAX_PER_HOUR: int = 20  # hard ceiling on alert emails / hour
    # Error LOG retention (the error_log table + admin viewer). 0 disables the
    # daily prune. Logging itself is on by default for 5xx (error_log.enabled).
    ERROR_LOG_RETENTION_DAYS: int = 90
    # Brute-force attempt rows carry client IPs and nothing ever removed
    # one, so they accumulated for the life of the instance.
    PUBLIC_LINK_ATTEMPT_RETENTION_DAYS: int = 90
    # How long an ENDED secret's record (recipients, view log) is kept. Its
    # content is destroyed the moment it ends, whatever this says. 0 = keep.
    SECRET_RETENTION_DAYS: int = 90
    # Max 4xx error events captured into the log per minute (global front-guard in
    # middleware/errors.py, mirrored to the edge nginx limit_req). Raise for fuller
    # scan visibility; it bounds the worst-case log-write rate during a probe storm.
    ERROR_LOG_SCAN_CAPTURE_PER_MIN: int = 300

    # --- Scan guard (v2.10.0, auto-block scanning sources) -------------------
    # Ships DISABLED: this is the only control in the product that DENIES service
    # to a caller, so an operator opts in. Every knob below is a registry tunable
    # (admin-editable at /admin/settings/scan-guard and on Advanced).
    #
    # Sizing against the reference instance (1664 offending requests / 93 IPs in
    # two months): threshold 3 over a 1h window blocks on the 4th offence, which
    # trips every burst source and every returning source (~95% of all hits),
    # while the 62 addresses that appeared once and never returned never trip -
    # correctly, since there is nothing left to block by the time they would.
    SCAN_GUARD_THRESHOLD: int = 3  # offences before a block
    # Credential failures are counted separately, at a much higher bar, because
    # legitimate users produce them and legitimate users never touch bait paths.
    #
    # What actually brakes a source, measured rather than assumed: the per-IP
    # login limiter answers 429 after RATE_LIMIT_LOGIN (10) attempts per 15 min,
    # and a 429 is not countable. So NO source - honest or hostile - can exceed
    # ~10 countable failures per 15-minute window, i.e. ~40 over the default
    # 1-hour window. The per-account lockout narrows it further for a KNOWN
    # email (5, then 423s, which are also uncountable) but not for a guessed
    # one, and a served lockout starts a fresh count, so "5 per account" is per
    # lockout cycle, not per hour.
    #
    # 15 therefore means: a source has to spend roughly half an hour doing
    # nothing but failing before it is blocked. A three-person office all
    # grinding to lockout at once lands on 15 and is served -
    # `check_ip_allowed` allows while count <= limit, so the 16th blocks; do NOT
    # "fix" that comparison to `<`, it re-bans exactly that office.
    #
    # The honest residual: on a single-user instance a stale password manager
    # and a slow stuffer are indistinguishable by volume, because the limiter
    # caps both at the same rate, and the shared-egress exemption needs
    # successes from two different accounts. Such a source is blocked for
    # block_minutes and self-heals; that is the trade this number makes.
    SCAN_GUARD_AUTH_THRESHOLD: int = 15  # credential failures before a block
    SCAN_GUARD_WINDOW_SEC: int = 3600  # ...within this window
    SCAN_GUARD_BLOCK_MINUTES: int = 60  # first block; doubles per strike
    SCAN_GUARD_MAX_BLOCK_MINUTES: int = 1440  # ceiling; there is no "permanent"
    # Only the api_404 signal uses this. A scanner walks many paths (113 distinct
    # in 19s was observed); every benign repeat-404 source - uptime monitor,
    # broken integration, mistyped bookmark, self-update poll - has exactly one.
    SCAN_GUARD_MIN_DISTINCT_PATHS: int = 15
    SCAN_GUARD_NETWORK_THRESHOLD: int = 3  # distinct BLOCKED IPs in one /24
    SCAN_GUARD_NETWORK_LOOKBACK_HOURS: int = 168
    SCAN_GUARD_MAX_NEW_BLOCKS_PER_MIN: int = 60  # bounds forged-XFF flooding
    # IPv6 escalation prefix. Default /64 keeps the upgrade behaviour-neutral.
    # Widening is an explicit admin choice and the floor is /56 - see
    # services/scan_guard.py::network_of for why /48 is never offered.
    SCAN_GUARD_NETWORK_PREFIX_V6: int = 64
    IP_BLOCK_RETENTION_DAYS: int = 90

    @property
    def database_url(self) -> str:
        return (
            f"mysql+pymysql://{quote_plus(self.DB_USER)}:{quote_plus(self.DB_PASSWORD)}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
            "?charset=utf8mb4"
        )

    @property
    def env_normalized(self) -> str:
        return self.ENVIRONMENT.strip().lower()

    @property
    def is_production(self) -> bool:
        # Accept "prod" as an alias and tolerate accidental whitespace /
        # mixed case so a typo like "Production " doesn't silently disable
        # COOKIE_SECURE force-true, AV_SKIP fail-fast, and the docs-disable
        # below.
        return self.env_normalized in _PRODUCTION_ALIASES

    model_config = {"env_file": ".env", "extra": "ignore"}


_PRODUCTION_ALIASES = frozenset({"production", "prod"})
_KNOWN_ENVIRONMENTS = _PRODUCTION_ALIASES | frozenset({"development", "test"})

# Every secret placeholder shipped in .env.example begins "change-" or
# "change_". Kept module-level so the regression test can assert it against the
# real .env.example rather than against a copy of the strings.
_PLACEHOLDER_RE = re.compile(r"^change[-_]", re.IGNORECASE)


settings = Settings()


# ---- Fail-fast on insecure defaults in production ---------------------------
def _fail_or_warn(message: str) -> None:
    if settings.is_production:
        sys.exit(f"FATAL: {message}")
    warnings.warn(message, stacklevel=2)


if os.environ.get("PYTEST_CURRENT_TEST") is None:
    # Hard-exit on a misspelled ENVIRONMENT so the prod safety rails below
    # aren't silently disabled (e.g. ENVIRONMENT="Production " left
    # is_production False and shipped insecure cookies + docs exposed).
    if settings.env_normalized not in _KNOWN_ENVIRONMENTS:
        sys.exit(
            f"FATAL: ENVIRONMENT={settings.ENVIRONMENT!r} is not recognised. "
            f"Use one of: {', '.join(sorted(_KNOWN_ENVIRONMENTS))}."
        )

    # Matched by PREFIX, not by literal. This used to compare against exact
    # strings, and those strings drifted away from the ones .env.example
    # actually ships - so `cp .env.example .env` + ENVIRONMENT=production booted
    # on the published JWT_SECRET and TUS_HOOK_SECRET, with every token
    # forgeable and every Fernet field decryptable. Every placeholder we ship
    # begins "change-" or "change_"; a real random secret doing the same is not
    # a practical concern, and the failure mode is a loud boot error.
    # tests/test_config_placeholders.py loads .env.example verbatim and asserts
    # each value here is still caught - that is what stops the drift recurring.
    _secret_fields = [
        ("JWT_SECRET", settings.JWT_SECRET),
        ("DB_PASSWORD", settings.DB_PASSWORD),
        # TUS_HOOK_SECRET is the load-bearing HMAC secret for the internal tusd
        # webhook - at its default an attacker who knows the placeholder can
        # forge upload envelopes.
        ("TUS_HOOK_SECRET", settings.TUS_HOOK_SECRET),
        # Not a Settings field (only the db container consumes it), but it does
        # reach the backend via `env_file: .env`, which makes this the one
        # boot-time place that can refuse a published default. Absent = no
        # opinion, so deployments that don't pass it through still boot.
        ("DB_ROOT_PASSWORD", os.environ.get("DB_ROOT_PASSWORD", "")),
    ]
    for name, value in _secret_fields:
        if value and _PLACEHOLDER_RE.match(value.strip()):
            _fail_or_warn(
                f"{name} is still at a shipped placeholder value. Set it to a "
                "strong random value (e.g. `openssl rand -hex 32`)."
            )

    if len(settings.JWT_SECRET) < 32:
        _fail_or_warn("JWT_SECRET is too short (min 32 chars).")
    if len(settings.TUS_HOOK_SECRET) < 32:
        _fail_or_warn("TUS_HOOK_SECRET is too short (min 32 chars).")

    # Loud, but NOT fatal. _fail_or_warn sys.exits in production, and a TLS-less
    # IdP on a private LAN is by definition a production deployment - using it
    # here would delete the very escape hatch this flag exists to provide.
    if settings.OIDC_ALLOW_INSECURE_HTTP:
        warnings.warn(
            "OIDC_ALLOW_INSECURE_HTTP=true - OIDC discovery, JWKS and the "
            "client-secret-bearing token exchange may run over plaintext http. "
            "Only safe on a trusted private network.",
            stacklevel=2,
        )

    # S3 backend selected but unconfigured → fail fast rather than 500 on first upload.
    if settings.STORAGE_BACKEND.strip().lower() == "s3" and not settings.S3_BUCKET:
        _fail_or_warn("STORAGE_BACKEND=s3 but S3_BUCKET is unset.")

    # AV_SKIP is meant for tests - in production, uploads must be
    # scanned before they're available for download. If both are
    # set, we crash on boot rather than ship infected files. NOT
    # `_fail_or_warn`: outside production AV_SKIP is the intended setting
    # (CI, e2e, the dev stack), and the warning printed "in production" on
    # every boot of every backend and worker process where there was none.
    if settings.AV_SKIP and settings.is_production:
        sys.exit(
            "FATAL: AV_SKIP=true in production. Antivirus scanning would be "
            "disabled and uploaded files served as `clean` without "
            "inspection. Set AV_SKIP=false."
        )

# In production, force secure cookies even if env says otherwise.
if settings.is_production:
    settings.COOKIE_SECURE = True
