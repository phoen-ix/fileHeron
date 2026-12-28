# Developer guide

Part of the [file:Heron](../README.md) documentation.

Detail-level invariants live in `CLAUDE.md` (the cross-cutting rules, the source of
truth for AI-assisted sessions) and `docs/engineering/<area>.md` (one deep dive per
subsystem, listed in CLAUDE.md's documentation map); this is the human walkthrough.

## Code layout

```
backend/app/
├── main.py            # FastAPI factory + middleware + exception handlers
├── config.py          # Pydantic Settings - fail-fast on insecure prod defaults
├── database.py        # SQLAlchemy 2.0 engine + Base + commit/rollback hooks (routes take get_db from dependencies.py)
├── dependencies.py    # get_current_user/_admin, get_actor, require_scope, require_2fa_complete
├── middleware/        # errors (envelope + error capture), request_id, security_headers, scan_guard, body_limit, gzip
├── models/            # SQLAlchemy models, one per domain
├── schemas/           # Pydantic request/response shapes
├── routers/           # routers (admin/* is a sub-package); mounted in main.py
├── services/          # business logic - routers stay thin
├── workers/           # ARQ worker config + cron functions
├── templates/email/{en,de}/   # Jinja2 templates + subjects.json
└── utils/             # crypto, geohash, ua_fingerprint, http_range, timeutil, …
alembic/versions/      # migrations (idempotent helpers in env.py)
tests/                 # pytest + pytest-asyncio (SQLite; autouse mocks for Redis/SSE)

frontend/src/
├── views/             # Vue Router pages
├── components/        # reusable widgets (NotificationBell, Pager, RichTextEditor, …)
├── composables/       # useUpload, useApiError, useDebouncedSearch, useSiteDateFormat, …
├── api/               # axios clients per domain
├── stores/            # Pinia (auth, ui, notifications)
├── config/            # adminNav.ts (admin sidebar map)
├── router/index.ts    # routes + guards (silent refresh, requires-2fa, requires-admin)
├── i18n/locales/{en,de}.json
└── styles/            # tokens.css, global.css
```

## Request flow (typical)

```
SPA → axios (refresh interceptor + paramsSerializer { indexes: null })
    → Traefik (host) → FastAPI router (Depends(get_actor): JWT or fh_<id>_<sec> bearer)
    → service module (logic + audit + notification dispatch)
    → SQLAlchemy session → MariaDB
```

Array query params need `paramsSerializer: { indexes: null }` → `?state=active&state=expired`
(FastAPI `Query(default=[])`), not `?state[]=active`.

## Auth specifics

- Access JWT: HS256, 15 min, `{sub, iat, exp, jti, type:"access"}`. Refresh: 64 random bytes, SHA-256 in DB, 7 d, httpOnly cookie scoped `/api/auth`, `SameSite=Lax`, `Secure` in prod.
- Rotation on every refresh; reuse of a rotated token revokes the **entire user family** (`refresh_token_reused`). `services/jwt_session.py::create_refresh_token` → `enforce_session_cap` enforces the session cap across all login flows (password / recovery / OIDC / WebAuthn / passkey / register-from-invite).
- **A session ends `auth.session_max_age_days` (default 30, `0` = never) after its sign-in**, however active it stays: rotation carries the sign-in time forward, refuses to refresh past the cap (`401 INVALID_REFRESH`, audited `session_max_age_reached`, the rest of the user's sessions untouched) and never issues a token that outlives it. The browser and the desktop client then ask to sign in again. Editable on the Sessions settings page.
- **API-token scopes** are deny-by-default: every `get_actor` route carries `Depends(require_scope(...))`, enforced only for `auth_via == "api_token"` (JWT/session + NULL-scope pass through).
- **Passkey sign-in** (`auth.passkey_signin`, off by default): `POST /api/auth/passkey/begin` + `/complete` sign in with a passkey alone - no account named in the options, user verification required, every failure one `401 PASSKEY_SIGNIN_FAILED`, and none counts towards the account lockout (limited per IP instead). While it is on, a passkey also counts as 2FA: a password sign-in answers `401 WEBAUTHN_REQUIRED` and finishes through `/api/auth/webauthn/*`, and an SSO sign-in is finished at `POST /api/auth/2fa/passkey/begin` + `/complete`.
- **Step-up re-authentication.** These routes also require the caller's own current password in the request body (`password`; a form field on the import), even with a valid session or API token: `POST /api/admin/backup/export`, `POST /api/admin/backup/import`, `POST /api/admin/users/{id}/erase`, `POST /api/account/api-tokens`, `POST /api/admin/api-tokens`, `POST /api/account/webauthn/register/begin`, `DELETE /api/account/webauthn/{id}` (JSON body), `POST /api/account/2fa/enable`, `POST /api/account/oidc/connect/start/{id}`, `POST /api/account/2fa/disable` and `POST /api/account/2fa/recovery-codes/regenerate` (the last two also take the current code or a recovery code; a wrong code answers `403 INVALID_TOTP` through the same gate), the self-update routes `POST /api/admin/system/update`, `/rollback` and `/update/now`, `PUT /api/admin/settings/auto-update` when it turns automatic updates on or changes them while they are on (turning them off needs no password), and `PUT /api/admin/settings/encryption` whenever it switches encryption at rest on or off. A wrong password answers **`403 INVALID_PASSWORD`** (never 401 - the caller IS authenticated), is rate-limited per user and audited as `step_up_failed`. SSO-only accounts have only a placeholder password; they set one through Forgot password first. No CLI resets a password; `scripts/reset_2fa.py` clears a lost second factor (operator guide §Operator escape hatches). The SMTP/IMAP test buttons ask for it (as `confirm_password`, `403 STEP_UP_REQUIRED` until given) only when a stored secret would go to another host, port or login, or to the saved server over a weaker transport (TLS off, certificate checks off); `PUT /api/admin/settings/imap` asks the same under "use my outgoing email login" when the save would send the stored SMTP password somewhere it does not go today, switching to that login included (`mail_test_gate.require_step_up`). A settings save that would do so with the mail server's own stored password answers `422 MAIL_PASSWORD_REQUIRED` until that password is sent again.
- **Approving a share** (`POST /api/shares/{id}/approve`) requires a `content_fingerprint` - the digest of the files as the approver saw them; a stale one answers `409 CONTENT_CHANGED`.
- **Self-update only moves forward.** `POST /api/admin/system/update` refuses a tag older than the running version (`409 DOWNGRADE_REFUSED`); go back with Rollback, which also restores the database schema pointer.

## Upload pipeline

```
client → POST /api/uploads/init (HMAC envelope; files row state=uploading)
       → POST /uploads/ (TUS; Upload-Metadata = fh_payload + fh_sig)
         → tusd → pre-create hook → /api/internal/tus-hooks (HMAC verify, Redis Lua quota reserve)
         → tusd writes ./data/uploads/<tus-id>
         → post-finish hook → backend finalises (shutil.move → ./data/files/yyyy/mm/<uuid>.bin,
           state=ready_unscanned) → enqueue av_scan_file → clean | infected
```

Direct uploads (≤ `MAX_DIRECT_UPLOAD_BYTES`) skip tusd via `POST /api/uploads/direct`.
Finalize uses `shutil.move` (rename fast path, else copy+unlink) - portable across
bind mounts; **don't** revert to `os.rename` (cross-device in containers).

## ARQ workers + cron

Config: `backend/app/workers/worker.py::WorkerSettings` (queue `fileheron:default`,
`max_tries=5` - `send_email_job` registers its own, see `workers/send_email.py` - all idempotent). A minute **dispatcher** (`workers/cron_dispatch.py`)
reads the per-cron schedule registry (`services/cron_schedule.py` + `cron.<name>.*`
settings) and enqueues jobs that are due; admins re-time them on
[Scheduled tasks](admin-guide.md#scheduled-tasks-adminscheduled-tasks). Defaults reproduce the
historical cadence.

<details>
<summary>Current cron jobs (defaults)</summary>

**Hourly-ish:** `expire_files`, `share_expiring_24h_warning`, `quota_reconcile`,
`cleanup_stale_uploads`, `cleanup_abandoned_uploads`, `cleanup_expired_tokens`,
`ops_check` (cron + Redis health → `ops_alert`), `disk_check` (low-storage flag),
`anomaly_check` (heuristic alerts), `rescan_inbound_attachments`,
`release_check` (~daily, at least hourly on the `testing` channel; filters backend `vX.Y.Z` tags, matched in full; pre-releases only on the `testing` channel, `updates.channel`).

**Every 5 min:** `imap_poll` (self-gated on `imap.enabled`/mode/interval), `expire_secrets` (ends and shreds expired secrets and any nobody can read any more, and closes unanswered secret requests past their time).
**Every minute:** `drain_pending_update` (applies a postponed update once transfers drain, and reports how a handed-off update ended).
**Daily 03:30:** `auto_update` (installs a newer release when automatic updates are on).

**Daily ~02:xx:** `analytics_aggregate`, `purge_old_quarantine`, `cleanup_pending_invites`,
`cleanup_read_notifications`, `prune_history`, `reclaim_orphaned_files`.

`prune_history` prunes `audit_log`, `download_log`, `email_log`, `login_attempts`,
`webhook_deliveries`, `error_log`, `inbound_messages`, ended secrets and ended secret requests (each window `0` disables).

**Every 10 min:** `encrypt_existing_files` (encryption at rest: encrypts stored files, deletes the copies they replace, releases uploads waiting for encryption; with the switch off it only does the last two).

**Event-driven:** `av_scan_file(file_id)` (quarantines on infection),
`encrypt_new_files` (encryption at rest: encrypts a scanned upload, then releases it) and
`send_email_job(...)` (resolves SMTP per job; permanent 5xx → `email_undeliverable` +
admin alert).

</details>

## Adding things

- **New admin setting:** add a key in `services/settings.py::Keys`; read via `settings_svc.get/get_bool/set_value`; add `GET`/`PUT` under `routers/admin/` (audit on PUT); Pydantic schema; a `frontend/src/views/AdminSettings<Feature>.vue` + route + `adminNav.ts` entry; an i18n key per locale (the parity test catches gaps).
- **New audit event:** add the string to `AuditEventType`; call `record_audit_event(...)`. The audit view is generic.
- **New notification category:** add to `NotificationCategory` + `_DEFAULT_CHANNEL`; add `templates/email/{en,de}/<slug>.{txt,html}.j2` + `subjects.json`; call `services/notification.py::dispatch(...)`. **Everything** goes through `dispatch` - never write `notifications` or send email directly.

## Migration discipline

Every revision uses the `_has_table` / `_has_column` / `_has_index` helpers (re-runnable
after a partial failure). Timestamps are **naive UTC** (`utils/timeutil.py::utc_now`).
Roll-forward only; restore from backup to roll back. MariaDB reserves `key` - backtick
reserved identifiers in raw SQL (SQLite tests miss it; the CI alembic-roundtrip against
real MariaDB catches it).

## Architecture

```
          Host: Traefik  (TLS + ACME + multi-app routing; denies /api/internal/*)
                    │
     ┌──────────────┼─────────────────────────┐
     │              │                         │
   /api       /uploads (TUS)                  /
     ▼              ▼                         ▼
  FastAPI ◄─hooks── tusd                 nginx (SPA)
  backend           │
     │        ./data/uploads/   (tusd working dir)
     │              │
     │              └─► finalize ─► ./data/files/{yyyy}/{mm}/{file-uuid}.bin
     │                               (or an S3-compatible bucket)
     │
 ┌─────────┬─────────┬──────────────┐
 │ MariaDB │ Valkey  │  ARQ worker  │ ─► ClamAV  (scan after finalize)
 │  12.3   │   9.2   │ jobs + crons │ ─► SMTP out · IMAP in · webhooks
 └─────────┴─────────┴──────────────┘

 updater-shim ─► updater-executor   (in-app Update: back up, pull, swap, verify, roll back)
```

- **Uploads:** the browser uses **Uppy + TUS**, resumable through any non-buffering proxy.
  - Files up to 100 MB go as one direct upload. An admin can lower that limit, not raise it.
  - API clients use any TUS library (`tuspy`, `go-tus`, raw curl) against the same endpoint.
  - tusd calls the backend on every upload event over HTTP hooks, so the backend decides who may upload what, and how much.
- **Downloads** stream from FastAPI via `FileResponse` + kernel `sendfile()`, fast even for 30 GB files, with resume (HTTP Range).
  - On S3 a plain file is a short-lived presigned redirect to the bucket; an [encrypted](operator-guide.md#encryption-at-rest) file is decrypted by the backend as it streams.
- **Virus scanning:** ClamAV scans each upload after finalize, before anyone can download it, up to clamd's own ~2 GiB ceiling; larger files are served flagged as not scanned. Infected files are quarantined and the parent share auto-revoked.
- **Encryption at rest** (optional, off by default): after the scan each file is rewritten as AES-256-GCM ciphertext under its own key, so backups, disk images and the bucket hold no readable file contents. See [Encryption at rest](operator-guide.md#encryption-at-rest).
- **The ARQ worker** runs the scans, outgoing mail, webhooks and the scheduled tasks (expiry, cleanup, the inbound-mail poll, the encryption backfill, the update check), each re-timed on [Scheduled tasks](admin-guide.md#scheduled-tasks-adminscheduled-tasks).
- **In-app updates:** the `updater-shim` container picks up an Update or Rollback requested in the admin console and runs `updater-executor`. See [Upgrades](operator-guide.md#upgrades).
  - By default it backs up the database and Redis, pulls the release's images and swaps the app containers.
  - It brings changed infrastructure along, checks health and rolls back on failure.
- **The desktop client** (Windows) uses the same REST API as the web app.
- Optional **S3-compatible** storage backend (see [storage backend](operator-guide.md#storage-backend-storage_backend)).

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.15, FastAPI, SQLAlchemy 2.0, Alembic, Pydantic v2, ARQ |
| Auth / crypto | argon2-cffi (Argon2id), PyJWT, py_webauthn, multi-provider OIDC code flow; cryptography (Fernet for secret fields, AES-256-GCM for files at rest) |
| Data / cache | MariaDB 12.3, Valkey 9 - Redis-compatible, the `redis` service (ARQ queue, rate limits, quota Lua, SSE pubsub) |
| Upload | tusd (Go) + Uppy (browser) + any TUS client (API) |
| Frontend | Vue 3, Vite, Pinia, Vue Router, vue-i18n, axios, dayjs, vitest - **no UI framework** (native `<input type=datetime-local>`); rich text via MIT ProseMirror |
| Antivirus | ClamAV (clamd) |
| Reverse proxy / TLS | Any reverse proxy on the host (Caddy, nginx, Traefik); nginx:alpine serves the SPA internally |
| Email / docs | aiosmtplib (SMTP), stdlib imaplib (inbound), reportlab (erasure-receipt PDF) |

## Running the dev stack

Auto-reload, HMR and the database exposed on `127.0.0.1:3307` (override with
`DB_EXTERNAL_PORT`). Run it from a separate clone: its project name keeps it off a
running stack's containers, not off that checkout's `data/`, so `make dev` refuses
while a container of another project mounts this one's.

```bash
cp .env.example .env       # required - the base compose fail-fasts on the secrets (dev.yml sets development itself)
make dev                   # COMPOSE_PROJECT_NAME=fileheron_dev docker compose -f docker-compose.yml -f docker-compose.dev.yml up
make dev-down              # never a bare `docker compose down`: that is the live project's
```

If your host user isn't UID 1000, first make the data dirs writable by the
containers: `docker run --rm -v "$PWD/data":/data alpine chown -R 1000:1000 /data/{uploads,quarantine,files,updater}`
(see [Common operational issues](operator-guide.md#common-operational-issues)).

## Running tests

```bash
make lint && make test                    # ruff + eslint + prettier + mypy, then pytest + vitest (needs backend requirements-dev.lock)
make test-mariadb                         # the real-MariaDB test files, in throwaway containers
COMPOSE_PROJECT_NAME=fileheron_dev docker compose -f docker-compose.yml -f docker-compose.dev.yml exec backend pytest -q   # backend (dev stack; the prod image ships no test deps)
cd frontend && npm run build              # vue-tsc type-check + Vite build (the pre-ship gate)
cd frontend && npx vitest run             # unit + i18n parity
```

CI (`.github/workflows/ci.yml`) runs:

- backend tests, Redis tests and a **MariaDB alembic-roundtrip** (every migration up + down)
- frontend type-check, lint and vitest
- the desktop-client tests on Ubuntu and Windows
- infra lint (shellcheck, actionlint, mypy, hadolint, `nginx -t`) and a dependency audit

[CONTRIBUTING.md](../CONTRIBUTING.md) has the full gate table.

## Screenshots and end-to-end tests

The Playwright journeys in `e2e/tests/` run against a real compose stack - always under
`COMPOSE_PROJECT_NAME=fileheron_e2e`, never the directory's default `fileheron`
([CONTRIBUTING.md](../CONTRIBUTING.md#end-to-end-playwright-against-a-real-compose-stack)).

- **`scripts/e2e.sh`** does it start to finish: builds the prod images, starts the stack (with a stand-in OIDC provider for the SSO journeys), runs every spec, then the docs tour as a render check, and tears it down.
- **One file:** `scripts/e2e.sh tests/user/shares.spec.ts`.
- **Coverage**, feature by feature: [`e2e/COVERAGE.md`](../e2e/COVERAGE.md).

Every screenshot in the docs comes from the docs tour (`e2e/docs/`), which seeds a demo
organisation through the API and photographs every screen into
[`docs/screenshots/`](screenshots/README.md). One command builds the prod images,
starts a throwaway stack, runs the tour and tears the stack down again:

```bash
cd e2e && npm ci && npx playwright install chromium && cd ..
scripts/docs-screenshots.sh                    # writes docs/screenshots/*.png
PORT_BASE=8080 scripts/docs-screenshots.sh ../shots   # another port / output dir
```

- **Stack:** compose project `fileheron_docs` on `127.0.0.1:${PORT_BASE:-24300}` (the API on `PORT_BASE+3`).
- **Refuses** a checkout with a `.env` or a non-empty `data/`: like the e2e stack it bind-mounts `./data`, so use a clean clone on a machine that also runs an instance.
- **In CI:** the **Docs screenshots** workflow (Actions, manual) runs the same script and returns the PNGs as an artifact.

## Coding conventions

- **Error envelope** on every 4xx/5xx: `{error, code, details, request_id}` - raise `AppError(status, code, message, details=...)`.
- **Naive UTC** everywhere except JWT `iat`/`exp` (aware UTC).
- **Email lookup** uses the plaintext `users.email` (normalised on write via `utils/crypto.normalize_email`).
- **Service-not-router** - routers parse + delegate + serialise; logic, audit, and notification dispatch live in `services/`.
- **CSS variables** for everything (`tokens.css`); no UI framework.
- **No comments** unless the WHY is non-obvious. Plain hyphens, never em/en dashes.
