# Settings reference

Part of the [file:Heron](../README.md) documentation.

Three configuration layers:

1. **Environment variables** (`backend/app/config.py`, via `.env`) - read at **boot**; the only place for secrets + infra. `↻` = also live-tunable on Advanced.
2. **Admin runtime settings** (`app_settings` kv, `/admin/settings/*`) - applied **live, no restart**.
3. **Per-user preferences** (`/account`).

### 1. Environment variables (boot)

The annotated source of truth is [`.env.example`](../.env.example). `↻` = also live-tunable
via `/admin/settings/advanced`.

<details>
<summary>App, database, Redis, auth</summary>

| Variable | Default | What it does |
|---|---|---|
| `ENVIRONMENT` | - (required; `.env.example` ships `production`) | Compose refuses to start without it. `production` forces `COOKIE_SECURE=true` and fail-fasts on placeholder secrets / `AV_SKIP=true`. |
| `LOG_LEVEL` | `INFO` | Python log level. |
| `APP_URL` | `http://localhost:8080` | Public URL baked into links when no `site.url` is set; WebAuthn/OIDC origin fallback. |
| `APP_NAME` | `fileHeron` | Brand name. ↻ (`branding.app_name`). Use the `file:Heron` spelling. |
| `DB_HOST`/`DB_PORT` | `db`/`3306` | MariaDB location. |
| `DB_NAME`/`DB_USER` | `fileheron`/`fileheron_app` | Database + app user. |
| `DB_PASSWORD` / `DB_ROOT_PASSWORD` | - (**required**) | App / root passwords. |
| `DB_POOL_SIZE` / `DB_POOL_MAX_OVERFLOW` / `DB_POOL_TIMEOUT_SEC` | `10`/`20`/`5` | The database connection pool: connections kept, extra ones under load, and how many seconds a request waits for one before it is answered `503 SERVER_BUSY` (with `Retry-After`). At most `DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW - 5` requests are handled at once (25 with the defaults), so MariaDB's `max_connections` must cover the pool plus one for the health check. |
| `REQUEST_QUEUE_WAIT_SEC` | `10` | How long a request waits at the door while that many are being handled, before it is answered `503 SERVER_BUSY` with `Retry-After`. A waiting request holds no thread and no database connection. |
| `REDIS_HOST`/`REDIS_PORT` | `redis`/`6379` | ARQ queue, rate limits, quota Lua, SSE pubsub. |
| `JWT_SECRET` | - (**required**, ≥32) | HS256 + HMAC key. |
| `JWT_ALGORITHM` | `HS256` | Access-token algorithm. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | Access-JWT lifetime. ↻ (5-1440). |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh-cookie lifetime. ↻ (1-365). |
| `SESSION_MAX_AGE_DAYS` | `30` | Days after sign-in a session can still be refreshed; `0` = no limit. ↻ (0-365). |
| `COOKIE_SECURE` | `false` | Forced `true` in production. |
| `MAX_ACTIVE_SESSIONS_PER_USER` | `10` | Per-user session cap. ↻ (1-100). |
| `ARGON2_TIME_COST` / `ARGON2_MEMORY_COST_KIB` / `ARGON2_PARALLELISM` | `3`/`65536`/`2` | Argon2id cost. |
| `ADMIN_BOOTSTRAP_EMAIL` / `_PASSWORD` | empty | Bootstrap/promote an admin on boot. |
| `TEST_ACCOUNT_EMAIL` / `_PASSWORD` / `_DISPLAY_NAME` | empty | Dev seed; refused in production. |

</details>

<details>
<summary>SMTP, IMAP, rate limits & lockout</summary>

| Variable | Default | What it does |
|---|---|---|
| `SMTP_HOST` | empty | **Empty (and none set at `/admin/settings/email`) → email is not sent.** Outside production it is printed to the container log; in production only its recipient and subject are logged. |
| `SMTP_PORT`/`SMTP_USER`/`SMTP_PASSWORD` | `587`/empty/empty | Connection + auth (DB overrides via `/admin/settings/email`). |
| `SMTP_FROM_EMAIL`/`SMTP_FROM_NAME` | `noreply@fileheron.local`/`fileHeron` | Envelope sender. The default is a placeholder: with `SMTP_HOST` set, a From at `.local`, `example.com` or a dotless domain is refused at send time. |
| `SMTP_HELO_HOST` | empty | EHLO/HELO name (empty = the From domain). |
| `IMAP_HOST`/`IMAP_PORT`/`IMAP_USER`/`IMAP_PASSWORD` | empty/`993`/empty/empty | Inbound mailbox (DB overrides via `/admin/settings/imap`; off unless enabled). |
| `IMAP_TLS_MODE`/`IMAP_MAILBOX` | `implicit`/`INBOX` | Inbound fetch tuning; both are overridden by the admin settings page. Poll cadence lives on [Scheduled tasks](admin-guide.md#scheduled-tasks-adminscheduled-tasks), not an env var. |
| `imap.require_known_sender` (admin setting) | `true` | Refuse mail whose sender address matches no enabled account, before anything is stored. **Turn it off if your instance accepts mail from people without accounts.** |
| `imap.tls_insecure` (admin setting) | `false` | Do not verify the mail server's certificate. Only for an internal server with a private CA - the connection stays encrypted, but an on-path attacker can impersonate the server and read the login. |
| `RATE_LIMIT_LOGIN` | `10` | Login attempts / IP / window (an IPv6 caller counts by its /64). ↻ |
| `RATE_LIMIT_REGISTER` | `3` | Register/forgot/verify / IP / window (an IPv6 caller counts by its /64). Forgot-password also sends one account at most 3 links an hour, whatever the source (not tunable). ↻ |
| `LOGIN_RATE_WINDOW_SEC` | `900` | Per-IP login window. ↻ |
| `LOCKOUT_THRESHOLD` / `LOCKOUT_DURATION_MIN` | `5`/`15` | Consecutive-failure lock + duration. ↻ |

</details>

<details>
<summary>Uploads, antivirus, storage, public links, downloads</summary>

| Variable | Default | What it does |
|---|---|---|
| `TUS_HOOK_SECRET` | - (**required**, ≥32) | HMAC for the tusd↔backend hook envelope. |
| `TUS_HOOK_ALLOWED_IPS` | `tusd` (compose) | Source allowlist for `/api/internal/tus-hooks`: host names (resolved on every hook), addresses and CIDR ranges. `docker-compose.yml` fills in `tusd`, the service name, when `.env` leaves it empty or out, so the standard setup sets nothing (through v2.37.0 the default was empty, which accepted any source). Never tusd's address: it changes whenever the container is recreated, and every resumable upload is then refused (`403 TUS_HOOK_FORBIDDEN`). A name that does not resolve allows nothing. A tusd outside the compose file: its name or range; `0.0.0.0/0,::/0` accepts any source. The HMAC envelope is required either way. Outside compose the app's own default is empty, which accepts any source. |
| `MAX_DIRECT_UPLOAD_BYTES` | `104857600` (100 MB) | Direct-multipart cap; larger → TUS. `104857600` is also the ceiling: the env value and the Advanced setting are both clamped to it, so it can be lowered, not raised. The backend itself refuses a `/api/uploads/direct` body over this setting's ceiling (`104857600`) plus 1 MiB with 413 `PAYLOAD_TOO_LARGE` (`middleware/body_limit.py`). ↻ |
| `UPLOAD_STALE_AFTER_HOURS` | `3` | When an `uploading` row is treated as abandoned. ↻ |
| `STORAGE_ROOT` / `TUS_UPLOAD_DIR` / `QUARANTINE_DIR` | `/data/files` / `/data/uploads` / `/data/quarantine` | **Must share one filesystem.** |
| `STORAGE_BACKEND` | `local` | `local` or `s3` (+ the `S3_*` variables below). |
| `S3_BUCKET` / `S3_REGION` | empty / `us-east-1` | Object store for `STORAGE_BACKEND=s3`. |
| `S3_ENDPOINT_URL` | empty | Blank = AWS; set for MinIO, localstack or any S3-compatible store. |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | empty | Blank = boto3's default credential chain (instance role, env, profile). |
| `S3_KEY_PREFIX` | empty | Optional key namespace inside the bucket. |
| `TUS_PUBLIC_BASE` | `/uploads/` | The path the browser reaches tusd at (nginx proxies it); the trailing slash matters for tusd's `-base-path`. |
| `STORAGE_LOW_THRESHOLD_PERCENT` / `_BYTES` | `5` / `10 GiB` | Low-disk degradation thresholds. ↻ |
| `CLAMAV_HOST`/`CLAMAV_PORT` | `clamav`/`3310` | clamd endpoint. |
| `AV_SKIP` | `false` | Skip scanning (CI/dev). **Refuses `production + true`.** |
| `AV_MAX_SCAN_BYTES` | `2147483645` | clamd's real scan ceiling. Do **not** raise it - see below. |

> **Antivirus coverage stops at ~2 GiB, and no configuration changes that.**
> clamd clamps `MaxFileSize` to `INT_MAX`, so `MaxFileSize 30G` in
> `docker/clamav/clamd.conf` really means 2147483645 bytes. Above that, clamd
> answers "clean" *without reading the file*. fileHeron still serves those
> uploads - the product supports files far larger than any scanner handles - but
> records them as `files.av_unscanned`, shows an **unscanned** badge next to them
> in the UI, and writes a `file_served_unscanned` audit event. Raising
> `AV_MAX_SCAN_BYTES` does not extend coverage; it only makes fileHeron report a
> verdict clamd never produced.
| `PUBLIC_LINK_PASSWORD_RATE_LIMIT` / `_WINDOW_SEC` / `PUBLIC_LINK_LOCKOUT_SEC` | `10`/`900`/`900` | Per-link password brute-force guard. ↻ |
| `PUBLIC_LINK_ATTEMPT_RETENTION_DAYS` | `90` | How long unlock attempts (they carry client IPs) are kept before `prune_history` removes them. |
| `PUBLIC_LINK_BASE_PATH` / `SECRET_LINK_BASE_PATH` / `REQUEST_LINK_BASE_PATH` | `/d` / `/s` / `/r` | The SPA routes a public link, a secret link and a secret-request link open. Code constants, not settings: the SPA's routes are fixed, so any other value would only produce dead links. |
| `SECRETS_MAX_VIEWS` / `SECRETS_MAX_EXPIRY_DAYS` / `SECRETS_MAX_LIFETIME_DAYS` | `100`/`90`/`90` | Ceilings for a secret: most views, latest expiry, longest life (`0` = no lifetime ceiling). ↻ |
| `SECRETS_PASSPHRASE_MAX_FAILURES` | `10` | Wrong passphrases before a secret is destroyed for that recipient (when that mode is chosen). ↻ |
| `SECRETS_PASSPHRASE_RATE_LIMIT` / `_WINDOW_SEC` / `_LOCKOUT_SEC` | `10`/`900`/`900` | Wrong-passphrase throttle per recipient and address, and how long a link is locked. ↻ |
| `DOWNLOAD_SIGNED_URL_TTL_SEC` | `900` | Signed-download-URL lifetime (30s-1h). ↻ |
| `DOWNLOAD_RESUME_CREDIT_HOURS` | `24` | How long a logged download lets the same user resume it for free (1-168h). Shorter tightens the download budget; longer suits clients that pause overnight. ↻ |

</details>

<details>
<summary>Security/2FA, anomaly, error alerting, retention, self-update, metrics</summary>

| Variable | Default | What it does |
|---|---|---|
| `REQUIRE_2FA` | `none` | Env fallback (`none`/`admins`/`all`); kv policy overrides. |
| `HIBP_ENABLED` | `true` | HaveIBeenPwned k-anonymity check. ↻ |
| `INVITE_TTL_HOURS` | `168` | How long an invitation link stays valid (new and renewed invitations), 1 to 720 hours. Admin: Sign-in policies. ↻ |
| `LANGUAGE_INFORMAL_DEFAULT` | `false` | How people are addressed where their language has two forms (German "Sie" / "du") and they have not chosen one themselves: off is "Sie", on is "du". It also decides how mails to people without an account and the pages a visitor sees are worded. Each person can pick their own form under Account. Admin: Branding. ↻ |
| `CLIENTS_FIND_ALL_STAFF` | `false` | Whom a client finds when they send a secret or ask for one: off, only their contacts (whoever invited them or shares a group with them); on, every employee and admin. Employees find every client either way, and a client's uploads always go to the whole company. Admin: Files & transfers, "Who sees whom". ↻ |
| `CLIENT_UPLOAD_RETENTION_DAYS` | `30` | How long the company keeps what a client sends, counted from when the files are ready; `0` keeps it until someone ends it. The client is not asked and cannot change it; every employee and admin can extend or end one upload on its page. Applies to new uploads. Admin: Files & transfers. ↻ |
| `SHARE_CREATE_LIMIT` / `SHARE_CREATE_LIMIT_API_TOKEN` | `60` / `600` | New shares one account may create in 15 minutes: by hand, and through an API token (counted separately, so automation does not use up a person's own sending). Past it the answer is `429 RATE_LIMITED` with the cap in `details`. Admin: Files & transfers. ↻ |
| `QUOTA_DEFAULT_CLIENT_GB` / `_EMPLOYEE_GB` / `_ADMIN_GB` | `5` / `0` / `0` | The storage limit a NEW account of that role starts with, in GB; `0` is unlimited. Read when the account is created (invitation accepted, created by an admin, first admin); existing accounts keep what they have and one person's limit is still set on that person's page. The setup wizard asks for the client value. Admin: Files & transfers, "Storage limit for new accounts". ↻ |
| `WEBAUTHN_RP_ID` / `WEBAUTHN_RP_NAME` / `WEBAUTHN_ORIGINS` | `localhost` / `fileHeron` / empty | Passkey RP id (= public hostname), name, allowed origins (empty → `APP_URL`). |
| `ANOMALY_ENABLED` | `true` | Hourly heuristic anomaly scan (alert-only). ↻ |
| `ANOMALY_MASS_DOWNLOAD_THRESHOLD` / `ANOMALY_MULTI_NETWORK_THRESHOLD` / `ANOMALY_LOGIN_FAILURE_THRESHOLD` | `100`/`4`/`50` | Anomaly thresholds: downloads per user per 15 min, distinct networks per user per 30 min, failed logins per address (IPv6: per /64) per 15 min. ↻ |
| `SCAN_GUARD_THRESHOLD` / `SCAN_GUARD_WINDOW_SEC` | `3` / `3600` | Scanner offences (probe-path or API 404 hits, see [scan guard](admin-guide.md#scan-guard)) from one address before it is blocked, and the window they are counted in. |
| `SCAN_GUARD_MIN_DISTINCT_PATHS` | `15` | An address must have hit this many distinct paths before it can be blocked; a monitor or broken bookmark repeating one path never qualifies. |
| `SCAN_GUARD_AUTH_THRESHOLD` | `15` | Wrong-secret auth failures from one address before a block (the auth signal is off by default). |
| `SCAN_GUARD_BLOCK_MINUTES` / `SCAN_GUARD_MAX_BLOCK_MINUTES` | `60` / `1440` | First block length, doubling per strike up to the ceiling; there is no permanent block. |
| `SCAN_GUARD_NETWORK_THRESHOLD` / `SCAN_GUARD_NETWORK_LOOKBACK_HOURS` / `SCAN_GUARD_NETWORK_PREFIX_V6` | `3` / `168` / `64` | Distinct blocked addresses in one /24 (IPv6: one /`PREFIX_V6`) within the lookback before the whole network is blocked. |
| `SCAN_GUARD_MAX_NEW_BLOCKS_PER_MIN` | `60` | Ceiling on new blocks per minute; bounds what a flood of forged `X-Forwarded-For` values could do. |
| `IP_BLOCK_RETENTION_DAYS` | `90` | How long expired scan-guard blocks (they carry client IPs) are kept before `prune_history` removes them. |
| `ERROR_LOG_SCAN_CAPTURE_PER_MIN` | `300` | Cap on scanner-noise rows the error log captures per minute (mirrors the edge `limit_req`); raise for fuller scan visibility. |
| `SETUP_TOKEN` | empty | Gates the anonymous `/setup` wizard while no admin exists; `install.sh` generates it and prints the `/setup?token=…` link. Empty = the old open wizard. |
| `ERROR_ALERT_COOLDOWN_MINUTES` / `ERROR_ALERT_MAX_PER_HOUR` | `15`/`20` | Error-alert anti-flood. ↻ |
| `ERROR_LOG_RETENTION_DAYS` | `90` | Error-log prune window (`0` disables). ↻ |
| `AUDIT_LOG_RETENTION_DAYS` | `365` | `prune_history` audit window (`0` = forever). ↻ |
| `DOWNLOAD_LOG_RETENTION_DAYS` / `EMAIL_LOG_RETENTION_DAYS` / `LOGIN_ATTEMPT_RETENTION_DAYS` | `90`/`90`/`30` | Log prune windows (`0` disables). ↻ |
| `WEBHOOK_DELIVERY_RETENTION_DAYS` / `IMAP_MESSAGE_RETENTION_DAYS` | `30`/`90` | Webhook + inbound prune windows. ↻ |
| `NOTIFICATION_READ_RETENTION_DAYS` | `3` | Read in-app notification cleanup. ↻ |
| `QUARANTINE_PURGE_AFTER_DAYS` / `ORPHAN_RECLAIM_AFTER_DAYS` / `TUS_UPLOAD_ABANDONED_AFTER_HOURS` | `90`/`7`/`24` | Quarantine purge / orphan reclaim / abandoned-upload windows. ↻ |
| `REFRESH_TOKEN_RETENTION_DAYS` / `INVITE_RETENTION_DAYS` | `30`/`14` | Token + invite retention. ↻ |
| `SECRET_RETENTION_DAYS` | `90` | How long the record of an ended secret is kept (its text is gone at once; `0` keeps it). ↻ |
| `FH_TAG` | required | GHCR image tag: a release (`v2.29.3`) or `latest`, which `.env.example` ships. `install.sh` writes the release it installed (`latest` resolved to its `vX.Y.Z`), and a re-run without `--tag` keeps it; the in-app updater rewrites it. Compose refuses to start without it. |
| `GHCR_OWNER` | `phoen-ix` | Registry owner of the app images (`ghcr.io/<owner>/fileheron-*`) - a fork's. The signature identity below follows it. Read by compose, the updater, `install.sh`, `scripts/deploy.sh` and `scripts/rollback.sh`. |
| `SHIM_REQUIRE_SIGNATURE` / `SHIM_SIGNER_IDENTITY_RE` | `true` / empty | Image signature check. The updater, `install.sh` and `scripts/deploy.sh` run only images signed by this repository's release workflow for the release being installed; `install.sh` and `deploy.sh` run cosign in a throwaway `alpine` container, so they need Docker Hub, the Alpine package mirror and Sigstore reachable. Only an explicit `false`/`0`/`no` turns it off - for a fork that does not sign, which then trusts its registry account alone. A fork that signs under a renamed repository sets the identity regexp; the signature must still have been made on `refs/tags/<tag>`. Set both in `.env` (for a first `install.sh`, in the environment too). |
| `UPDATER_HOST_WORKSPACE` / `UPDATER_HOST_STATE` | `${PWD}` / `${PWD}/data/updater` | The install directory and its `data/updater`, as the Docker daemon on the host sees them: the updater shim hands them to the update helper. Leave both empty (compose then uses the directory it is started from; `install.sh` writes the directory it installed into) unless the daemon reaches the install by another path. Before each update the shim checks that they are this install and otherwise fails the update with a message naming these two settings. |
| `UPDATES_DRAIN_MAX_WAIT_MIN` | `30` | Max wait for transfers to drain before a postponed update applies. ↻ |
| `UPDATES_BACKUP_DEFAULT` | `true` | Whether the Update dialog's "Back up database first" box starts checked. ↻ |
| `UPDATES_BACKUP_ON_DB_CHANGE` | `true` | Back up before updating whenever the release changes the database service, checkbox or not. ↻ |
| `UPDATES_BACKUP_KEEP` / `UPDATES_BACKUP_MAX_AGE_DAYS` | `3` / `30` | Retention of `backups/pre-update/`, applied on each update (0 = no limit; the newest is always kept). ↻ |
| `UPDATES_INFRA_SYNC` | `true` | Let an update fast-forward the checkout and recreate changed db/redis/clamav/tusd. ↻ |
| `UPDATES_AUTO_ENABLED` / `UPDATES_AUTO_SCOPE` / `UPDATES_AUTO_MIN_AGE_HOURS` | `false` / `patch` / `24` | Automatic updates: on/off, which releases (`patch`, `minor`, `any`) and how long a release must be public first. Changed on Status & updates, which asks for the admin password - not on Advanced. |
| `UPDATES_CHANNEL` | `stable` | Release channel: `stable` offers only full releases, `testing` also the pre-releases each tag is published as first. Changed on Status & updates, which asks for the admin password while automatic updates are on. |
| `BACKUP_RESTIC_REPO` / `BACKUP_RESTIC_PASSWORD` | empty | Optional offsite restic push - read by the host `scripts/backup.sh`, not by the app. |
| `DRILL_WORKDIR` | `<install-dir>/backups` | Where the restore drill builds its throwaway copy (`.drill-*`): a database plus every file, so it needs that much free space - never a tmpfs such as `/tmp`. Read by the host `scripts/restore_drill_e2e.sh`, not by the app; set it in the drill unit (`Environment=`) or `.env`. |
| `METRICS_BEARER_TOKEN` / `METRICS_ALLOWED_IPS` / `METRICS_CACHE_TTL_SEC` | empty/empty/`60` | `/api/metrics` auth + cache. |
| `HEALTH_DETAIL_TRUSTED_CIDRS` | empty | Comma-separated CIDRs whose callers get the full `/api/health` body (versions, pool stats, `degraded`); everyone else gets liveness only. Loopback is always trusted. Empty derives the container's own network (its /16, a /24 inside 192.168/16). A value **replaces** that derived network rather than adding to it: list the compose network too, or the updater executor's version poll gets liveness only and cannot confirm an update. |
| `WEBHOOK_OWN_NETWORK_CIDRS` | empty | Comma-separated CIDRs outgoing webhooks may never reach. Empty: in a container, the networks it is attached to and their gateways, read from its routing table, so a webhook cannot call the database, Valkey or another service of this stack; LAN receivers stay allowed. A value **replaces** that list: set it when the backend runs on the host network, which would otherwise count the whole LAN as its own. Unparseable entries are logged and ignored. |
| `OIDC_ALLOW_INSECURE_HTTP` | `false` | Disables HTTPS enforcement for OIDC discovery, JWKS, the authorization endpoint the browser is sent to **and the client-secret-bearing token exchange**. Only for a self-hosted IdP on a trusted private network with no TLS. |

SSO/OIDC providers are configured in the DB via `/admin/settings/sso`;
`OIDC_ALLOW_INSECURE_HTTP` above is the only OIDC env var, and it is env-only on
purpose so it cannot be flipped from a compromised admin session.

</details>

### 2. Admin runtime settings (hot - no restart)

Stored in `app_settings`; key list in `backend/app/services/settings.py::Keys`
(`smtp.password` + `imap.password` Fernet-encrypted). Each `/admin/settings/*` page is
described under [Policies & settings](admin-guide.md#policies--settings). The **Advanced** page is the
registry overlay for every `↻` env var above.

### 3. Per-user preferences (`/account`)

| Preference | Notes |
|---|---|
| UI language | `users.locale` (EN/DE); overrides browser language. |
| Default landing page | `home` / `outbox` / `inbox` / `new` / `account`. Unset: the start page where the admin switched it on, else Received (`inbox`). |
| Storage quota | `users.quota_bytes` (admin-set; NULL = unlimited). |
| Notification channels | Per category → `off` / `email` / `in_app` / `both`. **24 categories**: `share_created`, `share_files_added`, `share_expiring`, `share_pending_approval`, `share_approved`, `share_rejected`, `public_link_downloaded`, `secret_received`, `secret_viewed`, `secret_ended`, `secret_requested`, `secret_request_update`, `account_created`, `reset_password`*, `login_alert`*, `oidc_linked`, `file_quarantined`, `file_quarantine_released`, `file_quarantine_purged` (how a quarantined file of yours ended), `session_evicted`, plus admin-only `ops_alert`, `release_available`, `inbound_message`, `server_error`. (*locked on - can't be disabled.) **`ops_alert` is chosen per alert type**, 16 of them: by default the alarms are `both` (a scan that could not finish, ClamAV or Redis not answering, storage critically low or unreadable, a failed or repeatedly failing scheduled task, failing mail, a failed update) and the notices are `in_app` (update scheduled / started / finished, rollback started, orphaned files removed, unusual activity, a scan-guard block). |
| 2FA / recovery codes / passkeys | TOTP, 10 one-time recovery codes, WebAuthn credentials. |
| SSO connections / API tokens | Link/unlink OIDC; mint/scope/revoke your own tokens (if policy allows). |
