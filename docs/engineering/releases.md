# Release history: current state and per-tag migrations

Engineering deep dive, split out of `CLAUDE.md`. The root file keeps a short
summary and points here. Read this before changing the code listed below.

**Code:** `RELEASE_NOTES.md`, `client/RELEASE_NOTES.md`, `backend/alembic/versions/`

## Current state

Backend **`v2.43.0`** is the newest tag (2026-12-28): German and languages, from the promotion analysis. Each part has one list of its languages (`backend/app/languages.py` over `models.user.Locale`, `frontend/src/i18n/index.ts` `LANGUAGES`, `client/.../i18n.py` `LANGUAGES`); the two request shapes that still name a field per language are pinned (`tests/test_languages_one_list.py`). German "Sie" is the `de` wording and "du" an overlay holding only what differs (`users.formality` NULL/formal/informal, migration `202612280001`; `templates/email/de-du/`, `locales/de-du.json` in the web app and the client; `languages.chain`); the instance default is the tunable `branding.informal_default` (off) and `PATCH /api/account/locale` takes `formality`. What the server words itself is a phrase (`services/phrases.py`, `phrases.json` beside the mails): `phrases.say` keeps the English wording and the recipe, `notification.dispatch` words it for the bell's row and `email.render_email` for the mail; an ops alert's subject and headline are `ops.<reason>` with the reason as a "Kennung" row and `page_url` as the button; a scheduled task is `task.<name>.title` / `.help` and `CronSpec` has no description; `/api/admin/crons` returns `title`. The three security mails show the address; the SMTP test and the erasure receipt are in the asking admin's language. `docs/adding-a-language.md`, `scripts/language_report.py`, `docs/client-guide.de.md`. One migration; minor. Desktop **`client-v1.8.0`** is tagged beside it: one list of languages and the `de-du` overlay (`i18n.set_locale(code, formality)`, cached in `config.json`), the first start in the computer's language (`i18n.system_locale`), translated tabs (a tab's key is its label in the window's language, `MainWindow._tab`), calendar and role, Load more on both lists (`share_format.merge_page` / `has_more`), the share page follows the server's `viewer_can_*` flags, a client reads the company's retention in place of the expiry fields, and FastAPI's 422 becomes `FIELD_ERRORS` with field names and limits only. **`v2.42.0`** (2026-12-28): what outsiders see, from the promotion analysis. A deferred side-effect with a session of its own fires after the request gave its connection back (`database.run_after_release`; the webhook fan-out took a second connection per download and locked the app at 100 concurrent downloads), an exhausted pool answers `503 SERVER_BUSY` after `DB_POOL_TIMEOUT_SEC` (5), `/api/health` probes outside the pool, the thread limiter sits below the pool; public pages lead with the instance's name and end with `PoweredBy.vue` (`branding.powered_by`); a link may carry a readable name (`public_link.normalize_slug` / `set_slug`, token looked up first, migration `202612270002`) and counts every download (`download_count`); the archive is named after the subject; Replace on a file; a client's pages are worded from their side. One migration; minor. **`v2.41.0`** (2026-12-27): who sees whom, from the promotion analysis. A client's upload reaches another client only through a group with `groups.members_see_uploads` (migration `202612270001`, off for every existing group); staff send to anyone (`share.assert_may_send_outbound`) and a connection limits only what a client finds (`connection.staff_a_client_may_address`, `sharing.clients_find_all_staff`); `share.may_change_lifetime` / `may_end` are the one definition of who moves or ends a share, and a client's upload takes the admin's period (`share.client_upload_lifetime_sec`); a new account starts with `quota.default_for_new_account`; the company-inbox mark is out of the API; `GET /api/admin/users/{id}/live-shares` and `POST .../end-shares`; the share cap and its API-token twin are tunables; the 24-hour warning reaches group members and staff in the bell. One migration; minor. **`v2.40.0`** (2026-12-27): the first day inside the app, from the promotion analysis. `utils/emailing.send_email` returns a `Delivery` and both senders log `not_configured` as failed (`MailNotConfigured`); `/api/account/invite-info` and `sends_mail` in the admin status feed the invitation form's and the Overview's notices. `render_email` resolves the admin's app name itself (nine account mails never passed one); subjects of the three first mails lead with it. The wizard takes `company_name`, `timezone` and `features` (`setup.FEATURE_SWITCHES`). Defaults: start page off (`site.home_page_enabled`), landing Received, quarantine notice on, invitations 7 days (`security.invite_ttl_hours`). The SPA reads a 422's fields (`utils/validationError.ts`, names and limits only) and the two `novalidate` forms check themselves. No migration; a minor.
**`v2.39.0`** (2026-12-27): installing and the first day, from the promotion analysis. `install.sh`/`deploy.sh`/shim/executor let cosign bind the release (`--certificate-identity`, or a fork's regexp plus `--certificate-github-workflow-ref`) and read only the digest - cosign 3.1 prints no subject, and no release could be installed; `latest` is the version label read from the registry. `.env.example` names no install directory and the shim proves its host paths with a mark before it starts the executor (`--mount`, not `-v`). One compose project per install (`install.sh` derives and writes the name, `scripts/lib/install-env.sh` for `backup.sh`/`restore.sh`: environment over `.env`, refuse another install's stack). `restore.sh` validates what it restored; `backup.sh` says `.env` is not in it and records `data/updater/last_backup.json`; `services/backup_status.py` + the Backups card on the System page and `PUT /api/admin/system/env-copy-confirmed`. Unit templates + `scripts/ops/install-units.sh`, `install.sh --backup=yes|no`, an x86-64 check, `scripts/set_password_link.py`, `scripts/first_day_check.sh` as the CI job `first-day` (pushes, release gate, weekly). It also carries what was prepared as v2.38.2 and never tagged: axios 1.22.0 (GHSA-26pv-57r2-4g6r), a
Python lock refresh with Starlette 1.11.2, whose `FileResponse` opens the file itself (`_EncryptedFileResponse` now
overrides `_open_file`), Alpine 3.25.1, Node 26.15.1 and Valkey 9.2.2's rebuilt image. One fix: the SSRF guard (`utils/net.py`) judges a NAT64 answer
(`64:ff9b::/96`, what an IPv6-only host's resolver gives for an IPv4-only name) by the IPv4 address it carries and names a
refused address in its message - `ipaddress` files that range as reserved, so the release check, webhooks, OIDC discovery and
the mail tests were refused on such a host. The backend suite resolves no name on the network any more
(`conftest._fixed_name_lookup`): 22 tests had failed on a CI runner whose resolver gave api.github.com an address the guard refuses (the log does not show which). One audit exception,
pinned by `tests/infra/test_audit_exceptions.py`. No migration; a minor.
**`v2.38.1`** (2026-12-13): release tooling only - the testing host asks for the promotion of the pre-release it has soaked (`scripts/promote_when_soaked.sh`, `scripts/release/fileheron-promote.{service,timer}`, alert `PROMOTION_HELD`; see §Cutting a release). No change to the app, the images' behaviour or `docker-compose.yml`; a patch.
**`v2.38.0`** (2026-12-13): the audit of the reference host's logs. `WorkerSettings.keep_result
= 0` (arq kept a sent mail's kwargs - the whole mail - for an hour, and every backup copies `dump.rdb`); a direct Update
and a Rollback register their job so the drain worker reports the outcome (`maintenance.rollback_job`, ops reasons
`rollback_completed` / `rollback_failed`); `backup.sh` retention reads paths line by line (xargs split an install path
with a space); seven CLI scripts dispose the engine; and the worker's heartbeat (`services/worker_liveness.py`,
`live.worker`, `scripts/worker_health.py` as its compose healthcheck with a fallback for an older image). No migration,
no infra recreate, no client tag; a minor.
**`v2.37.2`** (2026-12-12): a share's page asks again while a link mail is pending (it said
"pending" until a reload), the frontend image upgrades its Alpine packages at build for zlib 1.4 (CVE-2026-4738;
nginx 1.31.11's image ships 1.3.2), Valkey 9.2.2 on Alpine 3.25, Python 3.15.3, Node 26.15.0 and a lock refresh; no
migration, the infra sync recreates `redis`, no client tag; a patch. v2.37.1 and v2.37.0 (2026-12-07): see `CLAUDE.md`
§Current state and the table below.
**`v2.36.0`** (2026-12-06): release channels. `server-release.yml` publishes every tag as a
GitHub pre-release and no longer moves `:latest`; `promote-release.yml` (manual: a pre-release newer than the newest
stable `vX.Y.Z`, 48 h soak or `skip_soak` with a reason appended to the release page) moves `:latest` to the same
signed images and flips the release to full. An instance's `updates.channel` (`UPDATES_CHANNEL`, default `stable`)
rides `PUT /api/admin/settings/auto-update` and its step-up gate; `testing` is also offered pre-releases, a change
re-runs the check, and on `stable` a cached pre-release is dropped first; `release.latest_prerelease` badges the offer.
v2.36.0 itself was the first pre-release and was promoted at once (`skip_soak`): every host ran v2.35.1, whose check
skips pre-releases, so nothing could have tested it. No migration, no compose change, no default move (every instance
starts on `stable`, which offers what was offered before), no client tag; a minor.
**`v2.35.1`** (2026-12-06): the restore drill reads an all-expired redis snapshot as
sound. Since v2.35.0 started Valkey on an empty dataset, every key carries a TTL (ARQ results 1 h, the health-check
key, in-progress markers); the drill loads the nightly snapshot ~1.5 h later, the loading server drops expired keys,
and `DBSIZE` 0 failed a sound 161-key backup on 2026-12-06 04:37. The drill and `restore.sh` now read
`valkey-check-rdb`'s `keys read` / `already expired` counts in the loader: empty and not-loaded still fail (the drill)
or warn (`restore.sh`), all-expired passes; the post-restart check applies only when the loader held keys. Also the
updater shim and the web app's build image on Alpine 3.25.0 (the shim's digest check takes one whole sha256 only),
shellcheck 0.12.0 in infra-lint, cryptography 51.0.1 and a lock refresh, Node 26.14.0. No migration, no compose
change, no default move, no client tag; a patch.
**`v2.35.0`** (2026-12-02): the fleet alignment (versions, tooling and container
hardening shared by every repository). **Valkey:** the `redis` service runs `valkey/valkey:9.2.1-alpine3.24` and
keeps its name, because the executor recreates only infra services that already have a container
(`run.py::plan_infra`); data moves to `data/valkey`, since Valkey reads a Redis 7.4+ RDB only under
`rdb-version-check relaxed`: the first start is empty (ARQ queue, rate-limit and lockout windows, SSE pubsub; quota
counters reseed from the database). The executor's pre-update snapshot check accepts the `REDIS` and the `VALKEY`
magic, and its disk estimate measures `data/valkey`. **MariaDB 12.3.4**, so `db` changes and the update backs up
first. **Frontend:** nginx runs as `nginx` from the start; the compose `cap_add` stays one more release for a Rollback
to the root-master image. **Libraries:** FastAPI 0.165, Starlette 1.10 (with ASGI spec < 2.4, which uvicorn reports,
FileResponse/StreamingResponse also listen for `http.disconnect`; the drain-counter test covers both ways out),
SQLAlchemy 2.1.9, pydantic 2.14.4; hashed locks from `scripts/lock.sh`; ruff 0.17.6 format and Prettier (width 120)
over the code, both in `.git-blame-ignore-revs`. **CI:** hadolint ignores DL3066 (the fleet names the images' own
users). No migration (the migration files are only reformatted), no default move, no client tag; a minor.
**`v2.34.0`** (2026-11-29): the audit of 2026-11-29 (logs, host, the code since
v2.31.0). **Mailed links:** four pages acted when they mounted - `ManageNotifications.vue` applied `?off=`, and
`ConfirmEmailChange` / `CancelEmailChange` / `EmailVerify` POSTed their token in `onMounted` - so a mail link scanner
that renders pages did it for the recipient: the reference host's Traefik log shows a user unsubscribed on 2026-11-20
08:59:29 and 2026-11-26 08:04:33, 76 and 33 seconds after the mail. `?off=` now offers and its button applies; the
other three go through `composables/useMailedLinkAction.ts`; `/one-click` (RFC 8058) is unchanged. Pinned over every
public route by `backend/tests/test_frontend_mailed_links.py` (no non-GET API call reachable from a public page's
mount code) and by use case U28, which fails against the old pages with the setting flipped. **Audit:**
`notification_preference_changed` (preference, from, to, `via` = `account` / `mail_link` / `one_click`; `via` is a
required keyword). **Logging:** `configure_logging` strips uvicorn's own handlers too; the four lines printed before
the start-up hooks stay plain, because a log config on a start command would have to run the previous release's image
as well (a first attempt added `--custom-log-dict` to the worker's compose command and was taken out for exactly that:
a Rollback would have started the v2.33.2 worker with an argument it cannot resolve). **Error log:**
`AppError(capture=False)` for the no-cookie refresh, 44 of the host's 241 rows; `TOTP_REQUIRED` stays captured.
**Backup import:** a topic preference's `topic` is validated before the import invalidates the shares. **Uploads:**
`CONCATENATION_REFUSED` at pre-create; measured on tusd v2.10.4, partial and final uploads fire pre-create, pre-finish
and post-finish alike, so there was no bypass. No migration, no host step, no default move, no compose change, no
client tag; a minor. **`v2.33.2`** (2026-11-28): the fleet pin round - ClamAV 1.5.5
(ten CVEs in parsers every upload reaches: OLE2, CHM, LZX, XAR, InstallShield, UPX/yC, the
phishing URL check), tusd v2.10.4 (upload-id hardening GHSA-4jc4-7xx3-gfcv; fileHeron runs
filestore and tusd mints every id, so not reachable), redis 8.12.0 (new line; its changes are
RediSearch/RedisBloom only, the entrypoint's privilege drop unchanged, so the measured `cap_add`
stays), nginx 1.31.10 (CVE-2026-132779, `ssl_early_data`, unconfigured - TLS ends at Traefik),
Dependabot #85-#87 (CodeQL actions, ruff, the frontend minor/patch group). An infra sync of
redis with the app stopped and no forced backup, then clamav and tusd after the verified app.
A patch: automatic updates install it. No migration, no host step, no default move; no client
tag. **`v2.33.1`** (2026-11-22). **`v2.33.0` is a tag with NO images**: its release run stopped at the e2e gate on use case U7, which clicked Save and reloaded in the same statement - the reload cancelled the PATCH before the browser sent it (the trace shows no request), green on a fast machine and red twice on the tag's run, after needing a retry on `main`. Tags are immutable, so the same work shipped as v2.33.1 with the test waiting for the "Saved." toast; `test_frontend_test_hygiene.py` now fails that shape (`click-then-leave`). **A run that is green only after retries is not green: read the `flaky` count before tagging.** **Alerts:** a clamd `ERROR` reply or a crashing scan job writes
`file_scan_failed` and sends the `av_scan_failed` ops alert at once (`workers/av_scan.py::_report_scan_failure`) - it was a
log line; `admin_alerts.OPS_REASONS` registers every ops reason with its group and default, `admin_alerts.ops_alert` is the
one "reason + detail" alert, and `cron_dispatch` alarms a task it cannot dispatch. An admin chooses per alert type
(`ops_alert:<reason>`, table `user_notification_topic_preferences`, migration `202611210001`); alarms default to `both`,
notices and the two flood-prone reasons (`anomaly`, `scan_guard_block`) to `in_app`. **Quarantine:** every path that ends
one tells the uploader (`quarantine_admin.tell_uploader`, categories `file_quarantine_released` / `file_quarantine_purged`,
four template files each), and the release route runs `share.notify_after_commit` - the sweep only looks 48 hours back.
**Hand-overs** (found by `e2e/tests/usecases/`, 27 chains in which every person acts in the browser): activating an
invitation answers `ActivatedInviteResponse` with a one-time set-password link (the dialog promised an SSO sign-in a staff
account cannot do), a forced reset answers `reset_url` (it showed a bare token), `ApiTokenListItem.disabled` marks a token an
admin switched off, the bell asks for nothing while `requires_2fa` holds, an empty FILTERED secrets or requests list says so
(`useHiddenByFilter`), and the share form lists maintenance mode among its blockers. **Frontend:** a field takes a click only
on its label's words and its control (`utils/fieldLabels.ts`), the popups share `usePopupList` / `useSuggestions`, and
`ShareResponse.recipient_users` names a share's people to whoever may see the roster. **Visibility** (2026-11-22): who may see a share, a file, a person or a group is tested at the routes with the refused person beside the allowed one (`tests/test_visibility_*.py`, `test_admin_routes_refuse_non_admins.py` over every served admin route); found on the way: approvers are staff only, recipients are no longer told that files await review, the lists' "Via group" filter reads `GET /api/groups/mine`. Minor; one additive migration, no
host step, one default move (ops alarms are mailed); no client tag. **`v2.32.0`** (2026-11-20): a public-link download is charged only with a ticket
minted by `POST /api/public/{token}/download-ticket` on a click (`public_link.issue_download_ticket`, bound to the
link id + one target, `downloads.signed_url_ttl_sec`), checked right before the decrement - a Microsoft 365 link
scanner had spent a two-download link 44 s after the mail went out; resumes and the `bytes=1-1` probe stay
ticket-free. `PATCH /api/shares/{id}/public-link` changes a link's download limit under the same URL
(`public_link.update_limit`, row-locked; widening by a non-admin passes create's approval checks and is refused on a
pending share; audit `public_link_updated`). `RecipientPicker` reopens its list on typing and ignores Enter until the
search settled - a second recipient could not be picked. The announcement decision locks the share row first in a
fresh transaction (`share.notify_if_downloadable`) and every writer runs it after committing (`share.notify_after_commit`:
scan release, `files-added`, approve) - a scan and a batch signal crossing had both decided "not yet". Minor; no migration, no host step, no default move; no
client tag (the client calls no `/api/public/` route). **`v2.31.1`** (same day): direct uploads (≤100 MB, web and desktop) and IMAP attachments
were staged `0600` by mkstemp and kept that mode through `finalize`, so clamd (its own uid) answered `Access denied`, the
file stayed `ready_unscanned` and its recipient mail never went out - since v1.21.0. `finalize` now leaves `0644`, and
`scan_stored` streams a file clamd cannot open, which the hourly sweep uses to clear files stuck before the update. The
release workflows publish only the tag's own section (`scripts/release_section.sh`) plus the client download links. A
patch: automatic updates install it. No migration, no host step, no default move; no client tag. **`v2.31.0`**
(2026-11-19): the round-3 audit - sign-out-others
continues the caller's session instead of minting one from a bare access token, the updater
executor acts on the job the shim validated and enforces the shim's downgrade/rollback rules
itself (a rollback runs the RUNNING release's executor), change password/email spend the
per-user step-up window, `?dt=` URLs honour the revocation mark, no Argon2id on the event loop,
the tus hook answers only its literal path, rate-limit windows self-repair their TTL; owner
decisions: staff (admin + employee) never auto-link SSO by email (`OIDC_LINK_FROM_ACCOUNT`) and
API tokens ignore the password-login lock. Minor because of the SSO change, so patch-only
automatic updates do not install it. No migration, no host step. Desktop **`client-v1.6.4`**
beside it: only http(s) URLs reach the browser, `CONIN$`/`CONOUT$`/`NUL .log` are device
names. **`v2.30.2`** (2026-11-15): prosemirror-model 1.25.13 (Dependabot
#80) and node 26.13.1 for the frontend's build stage. A patch: automatic updates install it. No
migration, no host step, no default move; no client tag. **`v2.30.1`** (same day):
`CSP_ENFORCE` in `.env` switches the
SPA's Content-Security-Policy from report-only (still the default: the S3 backend's presigned
redirects are outside the policy) to enforcing - `templates/fh-csp-mode.conf.template` is
rendered by the nginx image at start and two maps send the one policy under exactly one header
name; nginx sends no version (`server_tokens off`); dnspython 2.9.2 and opentelemetry-api
1.45.2 in the lock (CVE-2026-128089, CVE-2026-126360); CI's `nginx -t` renders the template
for both modes. A patch: automatic updates install it. No migration, no host step, no default
move; no client tag. **`v2.30.0`** (2026-11-08): the round-2 audit - disabling 2FA and
regenerating recovery codes go through `step_up` (403, throttled over both secrets), removing a
passkey is step-up gated, right-to-erasure clears `audit_log.ip` on the subject's own rows, a
request Session reads the settings table once, `admin_alerts.notify_admins` is pinned by an AST
test. Host step: `.env` must carry `ENVIRONMENT` (compose has no default any more); minor, so
patch-only automatic updates do not install it. No migration. Desktop **`client-v1.6.3`** is
tagged beside it: bug fixes (a file is downloadable only when `clean`, a lapsed session while
reading a public link signs out, tus retries 502/503/504). **`v2.29.4`** (2026-11-07): the full audit - eleven tracked crons
report the failures they swallowed (`cron_tracker.mark_failed`, pinned generically by
`tests/test_cron_failure_reporting.py`; `services/admin_alerts.notify_admins` is the one admin
fan-out), change-password and sign-out-others re-mint through `jwt_session.remint_session` and
write no login forensics, `auth.assert_account_may_sign_in` is the one account gate after a
verified credential, `utils/client_ip.get_client_ip` the one reading of the caller's address,
every clip on a String column derived from the column, every `Settings` field documented;
`docker-compose.yml` gives `FH_TAG` no default any more - a `.env` without the line makes
`docker compose` refuse instead of pulling `:latest` (`install.sh`, `.env.example` and the
updater executor write it); the updater shim is on alpine 3.24.4. No migration, no default
move. Desktop **`client-v1.6.2`** is tagged beside it: housekeeping only (one detail-view base,
one dialog chrome, dead keys removed). **`v2.29.3`** (2026-11-06): mail only - the EHLO name defaults
to the From domain (`utils/emailing.py`; was `getfqdn()`, the container id), a placeholder
From (`.local`, `example.com`, dotless) raises at send time when SMTP is configured, and
the `List-Unsubscribe` mailto uses the resolved `cfg.from_email`. No migration, no host
step, no default move; no client tag. **`v2.29.2`** (2026-10-31): the failed sign-in that locks an
account commits before it sends the lockout mail (`_maybe_send_lockout_email`) - the mail
log's insert waited out MariaDB's 50 s lock wait on the request's own `FOR UPDATE` and froze
the event loop meanwhile; an upload Retry reuses its file id and tus metadata, and drops them
after `TUS_ENVELOPE_EXPIRED`/`FILE_RECORD_MISSING`; frontend fixes (rich-text save, pending
invites, the release-check card, five a11y names, sortable `<th>`, the home page's h1);
python 3.15.2, node 26.13.0, redis 8.10.3 (an infra recreate of redis alone, app stopped, no
forced backup). No migration, no host step, no default move. Desktop client
**`client-v1.6.1`** is tagged beside it: Python 3.15.2, setuptools 84.2.1 (GHSA-xmj3-9gf7-h52w, low) - it
is in the .exe, not build-only: PyInstaller resolves keyring's jaraco/backports imports to
setuptools' vendored copies and bundles setuptools (`pyi_rth_setuptools` in the build log).
**`v2.29.1`** (same day): the infra sync also reads each
infra container's capabilities, read-only root and security options back from Docker and
recreates one that differs from the release (`_runtime_drift`) - the file-to-file
definition check compared the release with itself on a checkout already at the tag, which
left the reference host's tusd on default capabilities through the v2.29.0 update; the
backend `:latest` is a carbon copy of the signed manifest (`--prefer-index=false`) and the
release verifies every `:latest`; app-image pulls are quiet so the plan stays in the
200-line job log; pyasn1 0.6.5 (four quadratic-CPU decoding advisories in 0.6.4; reached only
through webauthn's android-key attestation, i.e. a step-up-gated passkey registration). No
migration, no host step, no default move.
**`v2.29.0`** (2026-10-30): the updater audit - every published
image is cosign-signed and the shim verifies the executor image (and the executor the app
images) before running anything, by digest; the shim refuses an update to an older version
than the daemon reports and binds a rollback to the version it recorded in the new root-owned
`data/updater-private/`; the executor's `/state` I/O is symlink-safe with no in-place
fallback and the `.env` rewrite is atomic; **every service is `cap_drop: [ALL]`** with a
measured per-service `cap_add` (reasons beside each in `docker-compose.yml`); the infra
images are pinned `tag@sha256` (`docs/engineering/self-update.md` §What the updater
trusts). No migration; one default move (signature verification ON, opt-out
`SHIM_REQUIRE_SIGNATURE=false`). The update recreates all four infra services (their
compose definition changed), db and redis with the app stopped and the forced backup.
**`v2.28.0`** (2026-10-23): Python 3.15.1 in the backend, worker and
updater-executor images (the backend image builds hiredis and PyYAML in a `deps` stage: no
cp315 wheels yet); no migration, no host step, no default move. Desktop client
**`client-v1.6.0`** is tagged beside it: Python 3.15 in the .exe, so it needs Windows 10 or
newer (`docs/engineering/desktop-client.md`).
**`v2.27.2`** (same day): a security patch - Pillow 13.0.0
(39 advisories) and certifi 2026.10.23 (emSign roots dropped) in the backend, images on
python 3.14.9, nginx 1.31.8, alpine 3.24.3; no migration, no host step, no default move.
**`v2.27.1`** (2026-10-17): a security patch - the frontend
image on `nginx:1.31.7-alpine3.24`, which fixes five nginx CVEs (plus vue-tsc 3.3.13 in
the dev tree); no migration, no host step, no default move.
**`v2.27.0`** (2026-10-11): passkey sign-in - a passkey alone
signs in, and counts as 2FA - behind one admin switch, off by default
(`auth.passkey_signin`, docs/engineering/auth.md §Passkey sign-in), one migration.
**`v2.26.0`** (same day): folder uploads - a file keeps the
folder it came from (`files.relative_dir`, one migration), the share and public pages
group by folder and the ZIP carries the tree (`LAYOUT_VERSION` 2) - plus a share label
that could name a file still pending review, and `/files-added` batches over 1,000.
**`v2.25.3`** (same day): a dependency refresh - the
backend lock and the frontend tree to current, the SPA built on Node 26, ruff 0.17.0,
and CI's linter images pinned where Dependabot looks (`.github/ci-tools/Dockerfile`).
Desktop client `client-v1.6.0` was prepared beside it on Python 3.14 and shipped with
v2.28.0 on Python 3.15. **`v2.25.2`**
(same day): the fixes of the 2026-10-10
audit - daily tasks run once on DST nights, IMAP Fetch now no longer 500s, a tab
from before an update reloads itself, mail survives an outage of an hour or
more, one IMAP blip no longer alerts, one mail per failed job, an answer to a
secret request can never become a link, the secret sweep reaches every active
secret, post-finish checks the tus file's size, clean DB connections on deploy -
and one default move, sessions ending 30 days after sign-in
(`auth.session_max_age_days`). **`v2.25.1`** (2026-10-02): `ops_check` retries a failed
ClamAV ping before alerting (a signature reload had mailed a false
`av_unhealthy` two days running), and the README's Architecture section is
current again. **`v2.25.0`** (same day): encryption at rest - every
stored file kept as ciphertext under a per-file key (`docs/engineering/storage-and-encryption.md`),
off by default, one migration - plus unlock-now, the pending email change on the
account page and the Overview's recent settings changes; tusd 2.10.1 rides the
infra sync. Desktop client **`client-v1.5.2`** ships beside it (outlined buttons
readable in light mode). **`v2.24.0`** (same day): secrets - a password or
short text readable a set number of times or until a date, then shredded - and
requesting one (`docs/engineering/secrets.md`); off by default, two migrations. Desktop client
**`client-v1.5.0`** ships beside it with a Secrets tab. **`v2.23.2`**
(2026-09-29): every step-up password
prompt is `StepUpDialog`, a popup (CLAUDE.md §Step-up re-auth). **`v2.23.1`** (same day):
every email's From was
RFC 5322 group syntax and none had a Date or Message-ID (`docs/engineering/mail.md`); nightly
backups are written owner-only (`backup.sh` under `umask 077`); pyjwt 2.14.0
(CVE-2026-102274) and one malformed key no longer fails a provider's whole JWKS;
the rest is code-scanning cleanup. **`v2.23.0`** (2026-09-28): a share's expiry clock and
its recipient mail start when its files can be downloaded; no share expires
during a live upload. **`v2.22.1`** (same day): public links are no
longer described as "shown once" - the share page always shows them again.
**`v2.22.0`** (same day): an address without an account no longer dead-ends the
new-share form, and the sender decides whether it is emailed the link.
**`v2.21.0`** (same day): the new-share form says
why it cannot be sent, recipients without an account (off by default, via the
emailed public link), and a public link counts as leaving the organisation for
share approval. **`v2.20.1`** (2026-09-26): the admin search's two
"Updates" results open Status & updates again. **`v2.20.0`** (same day):
automatic updates, off by default (`docs/engineering/self-update.md`). **`v2.19.1`/`v2.19.2`** (same day): an update keeps the
app down only while db/redis are recreated (clamav/tusd follow the verified
app), uvicorn's drain is bounded to 5s, and the updater-shim stops on SIGTERM.
**`v2.19.0`** (same day) is the release whose
updater backs up DB+Redis and syncs infra, and the one that moved MariaDB 11 ->
12.3, Redis 7 -> 8.10 and ClamAV 1.5.4 through it. Desktop client
**`client-v1.5.1`** (2026-10-02, a client-only patch: the share page shows its
public link, which it never did since v0.5.3) preceded 1.5.2; **`client-v1.5.0`**
shipped beside v2.24.0 with the Secrets tab, which needs a v2.24.0 server -
everything else still works from v2.6.1.
**`v2.17.0` is a tag with NO images** (its release run failed the dependency
audit on three anyio CVEs; tags are immutable, so the same commits shipped as
v2.17.1 plus the anyio bump). **v2.17.1 shipped a sidebar showing nothing but
"Overview"** (a `v-if` on the Overview link captured the categories' `v-else`;
no test mounted AdminLayout); v2.17.2 is that one-line fix plus
`tests/components/AdminLayout.test.ts`. **The reference host runs v2.33.2**
(seen in `docker ps` on 2026-11-29: an automatic update that night at 02:32 UTC; v2.33.1 the same way about 2026-11-23, v2.32.0 on 2026-11-21 02:32 UTC, v2.31.0 the same way the night before - its `updates.auto_scope` is `minor` and
`updates.auto_min_age_hours` 0, so minor releases install there too; v2.30.2 came by
`scripts/deploy.sh` on 2026-11-15, after the nightly backup unit run by hand, as for v2.30.1
the same morning; `CSP_ENFORCE=true` there since v2.30.1, so its SPA policy is enforced: no `csp` row in its error log from 2026-08-16 to
2026-11-14). Its move to v2.29.0 was
a manual Update from v2.28.0 (2026-10-30 22:55 UTC: the new executor verified
every image's signature and recreated db, redis and clamav onto the digest pins;
tusd kept its old container, without the capability drop, because the checkout
was already at the tag, so the definition check compared the file with itself -
recreated by hand on 2026-10-31, and the reason for v2.29.1; encryption at rest is
off there). v2.26.0 and later are MINOR
releases, which the default patch scope never installs - they wait for a click on
Update. The working tree's `scripts/` are live there
as always. Its infra has been on `mariadb:12.3.3` /
`redis:8.10.2` / `clamav:1.5.4` since the v2.19.0 update (API down ~70 s); db and
clamav were recreated by hand on 2026-10-10 on Docker Hub's same-tag rebuilds, which
the updater never pulls (it compares tags, not digests). The
default moves of v2.16.0, v2.19.0 and v2.25.2 (sessions end 30 days after
sign-in) are live there; v2.17.x, v2.18.0 and v2.19.1 through v2.25.1 move no
default.
`data/updater/rollback_target.json` holds the version BEFORE last, not the
running one. Images and working tree can diverge without any deploy - see `docs/engineering/deploy-and-backups.md` §Ops
on which half of a fix is live.

**Keep that line current on release.** It was once carried forward unread
through two releases; README's version badges read the git tags live, this line
does not.

### Cutting a release

1. Prepare the release commit (`RELEASE_NOTES.md`, the per-tag row below, §Current state here and in `CLAUDE.md`), push, wait for green CI.
2. Push the annotated tag `vX.Y.Z` (`-m "file:Heron vX.Y.Z"`). `server-release.yml` gates, builds, signs and publishes a GitHub **pre-release**: instances on the Testing channel are offered it, Stable instances, `:latest` and fresh installs are not. **A tag is built once, by its push:** `gate`'s step "A published release tag is never rebuilt" refuses a dispatch on the tag ref and any run for a tag whose release exists (it would re-sign under `refs/tags/vX.Y.Z`, rebuild the five images under new digests and turn a promoted release back into a pre-release). A dispatch from a branch builds `dev-<sha>`. A broken release ships as the next patch.
3. **The testing host asks for the promotion itself** where `scripts/release/fileheron-promote.{service,timer}` are installed (hourly, `scripts/promote_when_soaked.sh`; `--dry-run` says what it would do now). Promotion was a manual run, and on 2026-12-13 v2.37.0 to v2.37.2 were all still pre-releases because nobody had started it. The script starts `promote-release.yml` with the install time once ALL of this holds: the backend runs a `vX.Y.Z` image that GitHub lists as a pre-release; its container was created 48 h (+5 min) ago - an update recreates it, a reboot does not; every container is running and healthy and Docker restarted none of them since; `error_log` holds no row with `status_code >= 500` (server errors and failed scheduled tasks) since then. Anything else holds the release back: the unit fails ONCE per hold (`hold`, state in `/var/lib/fileheron-promote`), so `fileheron-alert-failure@` mails `PROMOTION_HELD` with the reason and the command to promote by hand, and not again every hour. It asks at most three times, six hours apart. GitHub out of reach is tried again silently. The host needs `gh` logged in for the unit's user with a token that may start workflows; the units live in `scripts/release/`, NOT `scripts/ops/`, because the operator guide copies `scripts/ops/fileheron-*` with a glob. The workflow stays the gate - it checks the release, the 48 h and every signature again. **By hand** (no timer, or a held release): after the tag has run 48 h on the testing host (the reference host is meant to run Testing), run **Promote release** with the time that host started running it, in UTC: `gh workflow run promote-release.yml -f tag=vX.Y.Z -f installed_at=2026-12-09T03:41Z`. Take it from the host's `update_completed` audit row, or `docker inspect -f '{{.State.StartedAt}}'` on its backend container, written `YYYY-MM-DDTHH:MM[:SS]Z` (no fraction of a second). The run refuses without `installed_at`, with a time before the release was published or in the future, and with less than 48 h since then. On the Testing channel the host checks for releases at least hourly; with automatic updates on, `updates.auto_min_age_hours` 0 makes it install the tag at its next 03:30 slot. The run verifies every image of the tag and pins its digest before it moves any `:latest`, so a refusal moves nothing; a registry error is retried, and a run that still fails leaves `:latest` partly moved and is re-run. One promotion runs at a time (concurrency group). It moves `:latest` to the same signed images and turns the pre-release into the full, "Latest" release; Stable instances are offered it from their next release check. An urgent fix may skip the soak: `-f skip_soak=true -f reason="..."` (then `installed_at` is not needed), and the reason is appended to the release page.
4. A testing release that misbehaves is never promoted; fix forward with the next patch.

### Migrations, host steps and default moves

A rollback past any migration below needs an
`alembic stamp` recovery (`git log -S 'alembic stamp'` finds the write-ups). Neither a host
step nor a default move is a searchable file change, so this table is their only
record.

| tag | migration | host step | default move / breaking API |
|---|---|---|---|
| v2.2.0 | `202607300001` `files.av_unscanned` | ClamAV 1.5.3 + worker `/state` mount | - |
| v2.3.0 | - | - | new `public_links:read` scope: a `shares:read`-only token now gets **403** on `GET /api/shares/{id}/public-link`, deliberately - that route returns the decrypted plaintext link URL |
| v2.5.0 | - | `docker compose up -d redis backend worker` (redis maxmemory headroom; operator-only secrets dropped from the app containers) | - |
| v2.7.2 | `202607310001` `av_unscanned` backfill | - | - |
| v2.8.0 | - | - | `imap.require_known_sender` **ON** - an instance accepting mail from addresses with no user account must turn it off at `/admin/settings/imap` |
| v2.9.0 | `202608070001` per-file approval state + `shares.approval_was_required`; `202608070002` `users.sessions_invalidated_at` | - | **six endpoints now require the caller's own `password`** (CLAUDE.md §Roles, permissions & security patterns); every new column defaults permissive/NULL |
| v2.10.0 | `202608080001` `ip_blocks` | - | scan guard ships OFF, so the upgrade is behaviour-neutral |
| v2.12.0 | `202608150001` `files.last_progress_at` | **`docker compose up -d tusd`** - its command changed (`post-receive` enabled, `-progress-hooks-interval=30s`) | - |
| v2.12.1 | - | **re-copy `scripts/ops/*`** - `OnFailure=` moved from `[Service]` (where systemd ignores it) to `[Unit]`; the host units are COPIES, so the fix reaches nothing until re-copied | - |
| v2.16.0 | - | - | **TWO default moves.** `error_alert.source_worker` **ON**: failed scheduled tasks now email admins, where alerting was per-task and opt-in - an instance that wants silence must turn it off (the per-task `cron.<name>.alert_on_failure` still overrides either way). And `unsubscribe_token.DEFAULT_TTL_SEC` 180d → **30d**; tokens already minted keep their baked `exp` |
| v2.16.1 | - | - | - (the `--no-deps` fix rides `updater-executor:<target_tag>`, which the shim pulls per run, so it applies to the update that INSTALLS it, not the one after) |
| v2.17.1 / v2.17.2 | - | - | - (admin nav restructure, no URL changed; v2.17.2 = the sidebar hotfix; `PATCH /api/account/admin-nav-open` now accepts only the six new category keys, and the SPA is its only caller; anyio 4.14.1 → 4.14.2. v2.17.0 is a tag without images - its run failed `dependency-audit` before building anything) |
| v2.18.0 | `202609240001` `users.email` + `invite_tokens.email` → `utf8mb4_bin` (MariaDB; lowercases first) | - (`SETUP_TOKEN` matters only to a not-yet-set-up instance; install.sh writes it. The updater-shim healthcheck is in `docker-compose.yml`: the executor recreates the shim on its new image but from the HOST's compose file, so it appears only where the checkout has been pulled - on the reference host, whose checkout is `main`, the next in-app update brings it) | `POST /api/admin/system/update` refuses a target older than the running version (`409 DOWNGRADE_REFUSED`). A rollback across the migration is safe: `stamp` leaves the binary collation, which older code only compares more strictly |
| v2.19.0 | - | - when the updater can sync infra (it fast-forwards the checkout, backs up, and recreates db/redis/clamav: MariaDB 11 -> 12.3 with `MARIADB_AUTO_UPGRADE`, Redis 7 -> 8.10, ClamAV 1.5.4); where it SKIPS (dirty/diverged checkout, override file, `COMPOSE_FILE`, no git) the log names `git fetch --tags && git merge --ff-only v2.19.0 && docker compose up -d --no-deps db redis clamav tusd`. The update TO v2.19.0 runs the new executor from the OLD SPA/backend (no checkbox, no options): the executor defaults do the backup. An old `data/redis/.gitkeep` may stay (uid 999, unlink warning; harmless) | **TWO default moves**, both updater: `updates.infra_sync` ON (an update recreates changed infra) and `updates.backup_on_db_change` ON (+ `updates.backup_default` ON: the Update dialog's box starts checked from the next update on). A MariaDB major cannot be rolled back in place - Rollback returns the app only |
| v2.19.1 | - | - (a user `command:` override for the backend needs `--timeout-graceful-shutdown 5` added by hand; the update TO v2.19.1 still stops the unbounded v2.19.0 backend, up to Docker's 10s grace) | - |
| v2.19.2 | - | - (the update TO v2.19.2 still stops the old, untrapped shim: 10s once, after `healthy`) | - |
| v2.20.0 | - | - | - (automatic updates ship OFF. New `PUT /api/admin/settings/auto-update` is step-up gated when it turns them on or changes them while on; `pending_update.requested_by_id` may be `null`, with a new `origin`) |
| v2.20.1 | - | - | - |
| v2.21.0 | `202609280001` `share_external_recipients` | - | - (recipients without an account ship OFF: `share.external_recipients.enabled` / `.offer_invite`). **Behaviour change for approval scope `outbound_to_clients` only:** a share created with a public link is now HELD, and attaching a link later to a live share the policy would hold answers `409 APPROVAL_REQUIRED` for non-admins (an exempt approver's own share passes). New optional `recipients.emails` on `POST /api/shares`; `external_recipients` on the share payload; `can_share_external` / `offer_invite_on_external` on `/me` |
| v2.22.0 | `202609280002` `share_external_recipients.send_link` | - | - (the link mail to an address without an account is the sender's per-share `email_external_link`, default true, and no longer follows `notify_recipients`; `external_recipients_emailed` on the share payload) |
| v2.22.1 | - | - | - |
| v2.23.0 | `202609280003` `shares.expires_in_sec` + `pending_added_notice` + `upload_batch_done` | - | - (behaviour: the recipient mail - and the link mail to addresses without an account - now waits for the virus scan, not just the upload; a preset expiry counts from ready; `expire_files` never expires a share with a live upload. New optional `expires_in_sec` on `POST /api/shares`, on the share, list and public payloads; `expires_at` is null while it is set) |
| v2.23.1 | - | optional: `chmod 700 backups backups/20*/ && chmod 600 backups/20*/*` tightens backups taken before (new ones are owner-only; `backup.sh` reaches a host with its checkout, which the updater fast-forwards where it can) | - (behaviour: every mail's From is quoted, and it carries Date, Message-ID, Auto-Submitted and X-Auto-Response-Suppress; the `ops_alert` subject carries its reason) |
| v2.23.2 | - | - | - (SPA only: the eight step-up password fields are one popup; no API change) |
| v2.24.0 | `202610010001` five tables: `secrets`, `secret_recipients`, `secret_group_members`, `secret_user_states`, `secret_access_events`; `202610020001` secret requests: `secret_requests`, `secret_request_targets`, `secret_request_group_members`, and on `secrets` a NULLable `created_by_id` plus `request_id`, `is_answer`, `answered_by_email`, `req_*`, `has_request_passphrase` | - | - (secrets ship OFF: `secrets.enabled`. New `/api/secrets*`, `/api/secret-requests*`, `/api/public/secrets/{peek,reveal}`, `/api/public/secret-requests/{peek,answer}`, six `secrets:*` token scopes (`secrets:request` asks), `/me` gains `secrets_enabled`, `can_send_secrets`, `can_send_secrets_external`, `secret_limits`; config import now also burns every active secret. `PUBLIC_LINK_BASE_PATH` is no longer read from the environment - the SPA only ever served `/d`, so a different value had only produced dead links) |
| v2.25.0 | `202610030001` encryption at rest: `files.enc_version` + `key_encrypted` + `release_verdict` (+ `ix_files_enc_state`), `inbound_attachments.enc_version` + `key_encrypted`, table `storage_purge_queue`; `downgrade()` REFUSES while any row is encrypted | - when the updater can sync infra (tusd v2.9.2 -> v2.10.1); where it SKIPS, `docker compose up -d --no-deps tusd` after the fast-forward the log names | - (encryption ships OFF: `storage.encrypt_at_rest`. New `GET/PUT /api/admin/settings/encryption` (PUT step-up gated BOTH ways), `POST .../retry-failed`, `POST /api/admin/users/{id}/unlock`, `GET /api/account/email`, `GET /api/admin/audit-log/settings-changes`; Rollback answers `409 ROLLBACK_BLOCKED_BY_ENCRYPTION` while encrypted files exist and the target predates the migration. Behaviour: an empty `FORWARDED_ALLOW_IPS=` now reaches uvicorn as `*`, not "" - it had trusted no proxy) |
| v2.25.1 | - | - | - (behaviour: `ops_check` alerts `av_unhealthy` only after 3 failed ClamAV pings over 20 s, not on one) |
| v2.25.2 | - | - | **`auth.session_max_age_days` = 30**: a session signed in more than 30 days ago ends at its first refresh after the update (browser and desktop client); `0` restores the old unlimited behaviour. Behaviour: the 02:xx daily tasks run once on DST nights; `send_email_job` retries for ~1 h 51 min (its own `max_tries`); `imap_poll` alerts only on an outage (15 min without a success) or a non-transient error; a cron failure mails an admin once; `run_poll`'s message count is `skipped_messages` |
| v2.25.3 | - | - | - (dependency refresh only: backend lock, frontend tree, the SPA built on Node 26; the backend image ships no curl - its compose healthcheck runs Python - and runs as `USER 1000:1000`; every Dockerfile hadolint-clean and gated at `style`. Desktop `client-v1.6.0`, prepared beside it and untagged until a Windows try-out, bundles Python 3.14 and needs **Windows 10 or newer**) |
| v2.26.0 | `202610100001` `files.relative_dir` (nullable) | - | - (behaviour: the bulk ZIP's `LAYOUT_VERSION` is 2, so a ZIP resume in flight across the update restarts once; a subject-less share's label never names a file pending review; the SPA sends `/files-added` in chunks of 1,000) |
| v2.27.0 | `202610110001` `user_webauthn_credentials.discoverable` (nullable) | - | - (passkey sign-in ships OFF: `auth.passkey_signin`, written through `PUT /api/admin/settings/twofa` - `passkey_signin`, omitted = unchanged. New `POST /api/auth/passkey/{begin,complete}` and `/api/auth/2fa/passkey/{begin,complete}`; `/api/config-public` gains `passkey_signin`, `WebAuthnCredentialItem` gains `discoverable`, the SSO second-factor redirect gains `&methods=`. Only with the switch ON: `POST /api/auth/login` answers `401 WEBAUTHN_REQUIRED` to an account with a passkey and no TOTP, and a passkey satisfies `is_2fa_required`) |
| v2.27.1 | - | - | - (security patch: the frontend image on nginx 1.31.7, which fixes five nginx CVEs) |
| v2.27.2 | - | - | - (security patch: Pillow 13.0.0 and certifi 2026.10.23 in the backend; images on python 3.14.9, nginx 1.31.8, alpine 3.24.3) |
| v2.28.0 | - | - | - (Python 3.15.1 in the backend, worker and updater-executor images; the backend image builds hiredis and PyYAML in a `deps` stage and its runtime stage stays compiler-free. Desktop `client-v1.6.0` tagged beside it: Python 3.15, Windows 10 or newer) |
| v2.29.0 | - | - where the updater fast-forwards the checkout (the executor recreates the shim with its new definition - the `/private` mount, `cap_drop`, `read_only`, `tmpfs` - at the end of the update). Where it SKIPS (dirty or diverged checkout, override file, `COMPOSE_FILE`, infra sync off): `git pull && docker compose up -d --no-deps updater-shim` afterwards; until then the shim verifies signatures but does not bind rollbacks, and says so once. The update recreates **all four infra services** - their compose definition changed (`cap_drop`/`cap_add`), and db, redis and clamav also run older builds than the pinned digests on most hosts - db and redis with the app stopped and the forced DB backup; the update TO v2.29.0 is supervised by the old shim (no verification) and runs the new executor (verifies the app images) | **image signature verification ON** (`SHIM_REQUIRE_SIGNATURE=false` is the fork opt-out; `SHIM_SIGNER_IDENTITY_RE` for a renamed repository). The shim refuses an update below the running version (`downgrade refused`) and a rollback to anything but the version it recorded in `data/updater-private/` (`rollback refused`; the first rollback after v2.29.0 has no record and is warned, not refused). Infra images pinned `tag@sha256` (a Dependabot digest bump is an infra recreate on the next update, like a tag bump). Shim `mem_limit` default 128m → 256m (cosign). **Every service drops all Linux capabilities** (`cap_drop: [ALL]`) and adds back the measured minimum of its image's root phase: db `CHOWN, DAC_READ_SEARCH, SETGID, SETUID`; redis those plus `FOWNER`; clamav `CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID`; frontend `CHOWN, NET_BIND_SERVICE, SETGID, SETUID`; backend/worker/tusd nothing. `GET /api/admin/system/update-jobs/{id}` caps `log_tail` at 200 × 2,000 chars and the free-text fields at 500 |
| v2.29.1 | - | - (a patch: automatic updates install it. The executor recreates any infra container whose running `CapDrop`/`CapAdd`/`ReadonlyRootfs`/`SecurityOpt` differs from the release - nothing on an install that updated to v2.29.0 normally; tusd where the checkout was already at v2.29.0 before that update) | - (the backend `:latest` is now the signed manifest itself; app-image pulls run `docker pull -q`; pyasn1 0.6.4 → 0.6.5 in the backend image) |
| v2.29.2 | - | - (a patch: automatic updates install it. The executor recreates redis alone - its pin moved to `8.10.3-alpine3.23` - with the app stopped and no forced backup; where infra sync skips, redis stays on 8.10.2 until `docker compose up -d --no-deps redis` after the ff) | - (images on python 3.15.2 and node 26.13.0. Desktop `client-v1.6.1` tagged beside it: Python 3.15.2 and setuptools 84.2.1 in the .exe) |
| v2.29.3 | - | - (a patch: automatic updates install it; no infra change) | - (mail: EHLO defaults to the From domain; a placeholder From is refused at send time) |
| v2.29.4 | - | `.env` must carry `FH_TAG` - compose has no `latest` default from this tag on; the in-app updater and `install.sh` write the line, a hand-kept `.env` without it makes `docker compose` refuse until `FH_TAG=v2.29.4` (or `latest`) is added (otherwise a patch: automatic updates install it; no infra change) | - (the 2026-11-07 audit: tracked crons report swallowed failures through `cron_tracker.mark_failed`, session re-mints are not recorded as logins, one account gate / cookie policy / IP helper / admin fan-out; a Scheduled-tasks row may turn red where a failure was hidden. Desktop `client-v1.6.2` beside it: housekeeping only) |
| v2.30.0 | - | `.env` must carry `ENVIRONMENT` - compose has no `development` default from this tag on (`${ENVIRONMENT:?}`); `install.sh` and `.env.example` set `production`, a hand-kept `.env` without the line makes `docker compose` refuse until `ENVIRONMENT=production` is added. Minor, so patch-only automatic updates do not install it. backend + worker share one `x-app-environment` block, so the worker gains the backend's compose defaults; `GHCR_OWNER` is read from `.env` for the shim | - (the 2026-11-08 round-2 audit: 2FA disable/regenerate through `step_up` (403, throttled over both secrets), passkey delete step-up gated, erasure clears `audit_log.ip` on actor rows, request-scoped settings cache, `admin_alerts.notify_admins` pinned by an AST test, TRY400/LOG004/RUF100/PLW2901 enabled; desktop client 1.6.3) |
| v2.30.1 | - | - (a patch: automatic updates install it; `CSP_ENFORCE=true` in `.env` is optional and needs `docker compose up -d frontend`) | - (the SPA's CSP can be enforced; nginx sends no version; dnspython 2.9.2, opentelemetry-api 1.45.2) |
| v2.30.2 | - | - (a patch: automatic updates install it) | - (prosemirror-model 1.25.13; node 26.13.1 builds the web app) |
| v2.31.0 | - | - (minor, so patch-only automatic updates do not install it; no infra change. The update TO v2.31.0 is supervised by the v2.30.x shim, which passes no hand-over env - the v2.31.0 executor then enforces the downgrade and rollback rules itself. From v2.31.0 a Rollback runs the RUNNING release's executor, not the target's) | **Behaviour change: staff accounts (admins AND employees) no longer auto-link SSO by email** on their first SSO sign-in - `OIDC_LINK_FROM_ACCOUNT`, they connect once from Account settings; existing links and clients are unchanged. API tokens keep working while the owner's password sign-in is locked (`ACCOUNT_LOCKED` no longer refuses them; disabled still does). Sign-out-others continues the caller's session (sign-in time and absolute end) and mints nothing without a live refresh cookie. Change password/email spend the per-user step-up window (still 401 `INVALID_CREDENTIALS`, `step_up_failed` rows). `?dt=` URLs carry an issue time and honour the revocation mark (format `<user>.<iat>.<exp>.<sig>`, domain v2: a URL minted before the update is refused once). The tus hook answers only its literal path. Desktop `client-v1.6.4` beside it (the 2026-11-19 audit) |
| v2.31.1 | - | - (a patch: automatic updates install it; no infra change) | - (direct uploads are stored `0644` so clamd can open them - broken since v1.21.0; a file clamd cannot open is streamed instead, so files stuck before the update clear on the next hourly sweep; release pages carry only their own section; frontend image on nginx 1.31.9) |
| v2.32.0 | - | - (minor: installed automatically only with `updates.auto_scope` `minor`/`any`, as on the reference host; no infra change) | **Behaviour change: a public-link download needs a click ticket** - a bare GET of `/api/public/{token}/files/{id}/download` or `/download-zip` answers 403 `DOWNLOAD_TICKET_REQUIRED`; scripts POST `/download-ticket` first. A link's download limit is editable (`PATCH /api/shares/{id}/public-link`). The recipient picker reopens its list for the next recipient. The announcement decision (`share.notify_if_downloadable`) locks the share row first in a fresh transaction and runs after every writer commits (scan release, `files-added`, approve), so a scan and a batch signal crossing no longer leave the mail to the minute sweep |
| v2.33.1 (v2.33.0: tag only, no images) | `202611210001` `user_notification_topic_preferences` (additive: one new table, nothing altered; a rollback past it needs the `alembic stamp` recovery) | - (minor: installed automatically only with `updates.auto_scope` `minor`/`any`, as on the reference host; no infra change) | **Default move: ops ALARMS are mailed** - an admin without a stored choice now gets mail as well as the bell for `av_scan_failed`, ClamAV/Redis down, storage low or unreadable, a failed or repeatedly failing task, failing mail, a failed update; notices, `anomaly` and `scan_guard_block` stay bell-only; a stored `ops_alert` category choice keeps applying to every type. Two new notification categories (`file_quarantine_released`, `file_quarantine_purged`, default `both`) and their templates. API: `POST /api/admin/invites/{id}/activate` answers `ActivatedInviteResponse` (the user item plus `set_password_url`, `set_password_expires_at`); `ForcePasswordResetResponse.reset_url`, `ApiTokenListItem.disabled`, `ShareResponse.recipient_users` and `PreferenceItem.topic`/`group` are added fields. A quarantine release announces the share it restores. **Behaviour change: approvers are staff** - `share_approval.can_approve` refuses a client even when on the approver list or in a listed group, and `PUT /api/admin/settings/share-approval` answers `400 APPROVER_MUST_BE_STAFF` for one. `files_awaiting_review` and `content_fingerprint` are empty for a viewer who neither owns the share nor decides on it, and a non-owner's list row counts no file awaiting review. New route `GET /api/groups/mine` (the caller's own groups, any role) |
| v2.33.2 | - | - (a patch: automatic updates install it. The executor recreates redis - its pin moved to `8.12.0-alpine3.23` - with the app stopped and no forced backup (db unchanged), then clamav (`1.5.5`) and tusd (`v2.10.4`) after the new app is verified; where infra sync skips, all three keep their old versions until `git fetch --tags && git merge --ff-only v2.33.2 && docker compose up -d --no-deps redis clamav tusd`, and the ClamAV/tusd fixes arrive only with it. A Rollback moves only the app, so v2.33.1 then runs on the new infra) | - (frontend image on nginx 1.31.10; the web app's minor/patch library group #87) |
| v2.34.0 | - | - (minor: installed automatically only with `updates.auto_scope` = `minor`. `docker-compose.yml` is unchanged, so the executor recreates only the app containers and a Rollback to v2.33.2 needs nothing) | - (no default moves. Behaviour: the footer's `?off=` link and the confirm / cancel / verify links open a page that waits for a button instead of acting on load; mails already sent keep working. New audit event `notification_preference_changed`; new error code `CONCATENATION_REFUSED` on the tus pre-create hook; `AppError` takes `capture=False`) |
| v2.35.0 | - | - (minor: installed automatically only with `updates.auto_scope` = `minor`. `docker-compose.yml` changes: `db` (MariaDB 12.3.4) forces the pre-update backup, then `db` and `redis` are recreated with the app stopped; `redis` runs Valkey 9.2.1 on an empty `data/valkey` (queued jobs dropped, rate-limit and lockout windows reset). Where infra sync skips: `git fetch --tags && git merge --ff-only v2.35.0 && docker compose up -d --no-deps db redis clamav tusd`. Optional afterwards: `sudo rm -rf data/redis`. A Rollback to v2.34.0 moves only the app and keeps Valkey) | - (no default moves. The frontend image's nginx runs unprivileged) |
| v2.35.1 | - | - (a patch: automatic updates install it. `docker-compose.yml` unchanged, so no infra recreate and no forced backup; the executor recreates the updater shim on its v2.35.1 image (Alpine 3.25.0) as its last step. The drill fix lives in `scripts/`, which run from the checkout: where infra sync skips, `git fetch --tags && git merge --ff-only v2.35.1`, or the 2026-12-13 drill fails the same way) | - (the restore drill passes a snapshot whose keys have all expired; empty and not-loaded snapshots still fail it) |
| v2.36.0 | - | - (minor: installed automatically only with `updates.auto_scope` = `minor`. `docker-compose.yml` unchanged. **From this tag on a release is a pre-release until `promote-release.yml` runs**: hosts are offered it only on the `testing` channel until then, and `:latest` / fresh installs follow promotions only. v2.36.0 was promoted at once, because hosts before it cannot see pre-releases) | **New setting `updates.channel`, default `stable`** - exactly the old offer (full releases only); `UPDATES_CHANNEL` in `.env` sets it for an instance that never saved one. `AutoUpdateSettingsResponse.channel`, `VersionInfo.latest_prerelease` and `AutoUpdateStatus.channel` are added fields; a channel change while automatic updates are on needs the password |
| v2.37.0 | `202612060001` (`users.oidc_subject` to `utf8mb4_bin`: comparisons only get stricter, no data step; guarded, MariaDB only) | - (minor: installed automatically only with `updates.auto_scope` = `minor`. `docker-compose.yml` and `docker/clamav/clamd.conf` change, so the executor recreates `redis` (`cap_add: KILL`, so tini can pass the stop signal to Valkey: no more SIGKILL on stop), with the app stopped and no forced backup (db unchanged), then `clamav` (encrypted and over-limit archives answer an alert and are stored `av_unscanned`) and `tusd` (`-disable-download`) after the new app is verified. Where infra sync skips: `git fetch --tags && git merge --ff-only v2.37.0 && docker compose up -d --no-deps --force-recreate redis clamav tusd` (`--force-recreate`: compose does not see a changed `clamd.conf`, and the executor's own skip message leaves it out). **One-time:** the release cache now records the URL it was read from (`release.source_url`), so after the update an automatic update waits for the next successful release check. **Host steps the updater does not do:** re-copy `scripts/ops/fileheron-backup.service` and `fileheron-restore-drill.service` to systemd and `daemon-reload` (TimeoutStartSec 6h); the nightly backup needs rsync >= 3.1.3 (files/ and quarantine/ become `--link-dest` trees; the first night copies everything once); `install.sh` / `deploy.sh` verify image signatures with cosign (Docker Hub, the Alpine mirror and Sigstore must be reachable; `deploy.sh` exits 4 when it cannot verify; `SHIM_REQUIRE_SIGNATURE=false` for forks that do not sign); `TUS_HOOK_ALLOWED_IPS=tusd`, not an address; on S3 the bucket policy should allow `s3:ListBucket` (without it, one HEAD per ZIP member, warned once). Desktop client 1.7.0 ships beside it) | **Step-up:** `POST /api/account/2fa/enable` and `POST /api/account/oidc/connect/start/{provider_id}` need the account password (`403 STEP_UP_REQUIRED`; an SSO-only account sets one through Forgot password first) and mail a notice. **Retired error code** `INVALID_RECOVERY_CODE`: `/api/auth/2fa/complete` answers `INVALID_RECOVERY` like `/login/recovery`. `GET /api/notifications` ignores `unread`. Bodies over 64 KiB (`/api/telemetry/`), 1 MiB (other JSON) or an upload's ceiling + 1 MiB get `413 PAYLOAD_TOO_LARGE`. Webhooks to the instance's own networks and gateway get `400 URL_BLOCKED` (`WEBHOOK_OWN_NETWORK_CIDRS` overrides). Mail settings that would send the stored password to a new host, port, user or weaker transport answer `422 MAIL_PASSWORD_REQUIRED`. Default moves: the `immediate` email-change mode applies at once only to admin changes; a lockout refuses only the password paths; the release check runs at least hourly on `testing`; encrypted/over-limit archives are `av_unscanned`. Added fields: `ShareResponse.viewer_can_fetch_files`, `CronScheduleItem.runs_every_minutes`, the import preview's `smtp_relay` / `smtp_user` / `error_alert_recipients` / `updates_api_url` / `encryption_at_rest_turned`. New CLI `scripts/reset_2fa.py` |
| v2.37.1 | - | - (a patch: automatic updates install it. `docker-compose.yml` changes only the backend and worker environment, which every update recreates; no infra recreate, no forced backup. The default lives in the checkout's compose file: where infra sync skips, it arrives with `git fetch --tags && git merge --ff-only v2.37.1`, and until then the old empty default stays) | **Default move:** `TUS_HOOK_ALLOWED_IPS` is `tusd` in compose when `.env` leaves it empty or out (was: empty = any source, HMAC envelope only). A host that set `tusd` for v2.37.0 sees no change; a tusd outside the compose file needs its own name or range, or `0.0.0.0/0,::/0` |
| v2.37.2 | - | - (a patch: automatic updates install it. `docker-compose.yml` changes only the Valkey image (9.2.2 on Alpine 3.25, digest-pinned), so the infra sync recreates `redis` with the app stopped and no forced backup; `data/valkey` stays. Where infra sync skips: `git fetch --tags && git merge --ff-only v2.37.2 && docker compose up -d --no-deps redis`) | - |
| v2.38.0 | - | - (a minor: automatic updates install it where their scope includes minors. `docker-compose.yml` changes only the worker's healthcheck (`scripts/worker_health.py` where the image has it, the old Redis ping otherwise), which every update recreates; no infra recreate, no forced backup. **Backups from before it:** `redis.rdb` in `backups/<date>/` and `backups/pre-update/` can hold mails sent in the hour before that backup - they rotate out by retention, restic keeps its snapshots for as long as its policy says) | **Default move:** two new ops alert types, `rollback_completed` (bell) and `rollback_failed` (email + bell); `update_completed` / `update_failed` now also follow an Update started from the dialog. `GET /api/admin/system/status` and `/system/live` gain `live.worker` (additive). The worker container reads `unhealthy` after five minutes without a heartbeat (was: only when Redis did not answer) |
| v2.38.1 | - | - (a patch: automatic updates install it; nothing changes for an instance, `docker-compose.yml` is unchanged. **Testing host only:** `sudo cp scripts/release/fileheron-promote.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now fileheron-promote.timer`, with `gh` logged in for the unit's user; `fileheron-alert-failure@.service` must be installed for the `PROMOTION_HELD` mail) | - |
| v2.39.0 | - | **Units are templates:** `scripts/ops/fileheron-*.service` carry `@INSTALL_DIR@`/`@USER@`/`@GROUP@`/`@PROJECT@` and must not be copied by hand any more; installed copies keep working, `sudo scripts/ops/install-units.sh [--drill]` renews them (reference host: rendered they read as before, `--to=DIR` to compare). `restore.sh` runs `restore_validate.py` and exits 1 when it fails; `backup.sh` writes `data/updater/last_backup.json`; both read `.env` UNDER the caller's environment and refuse another install's stack. The shim's host-path check (`host_paths_are_this_install`) first runs on the update AFTER this one; a host whose `.env` holds wrong `UPDATER_HOST_*` then gets a failed job naming them. `docker-compose.yml` changes only the Valkey digest (9.2.2 on Alpine 3.25, rebuilt upstream), so the infra sync recreates `redis` with the app stopped and no forced backup; `data/valkey` stays. The updater shim moves to its v2.39.0 image (Alpine 3.25.1). Where infra sync skips: `git fetch --tags && git merge --ff-only v2.39.0 && docker compose up -d --no-deps redis`. A minor: automatic updates install it where their scope includes minors. (v2.38.2 was prepared and never tagged; its changes are in this release.) | - (`.env.example`: `UPDATER_HOST_WORKSPACE`/`_STATE` ship empty; nothing changes for an existing `.env`) |
| v2.40.0 | - | - (a minor; `docker-compose.yml` unchanged. A host that wants the start page back switches it on under General after the update.) | **Three defaults move for a key that has no stored row:** `home_page.enabled` true -> false (`site.home_page_enabled`; landing falls back to Received), `quarantine.notify_admins` false -> true (`quarantine.notify_admins_enabled`), invitation validity 24 h -> 168 h (new tunable `security.invite_ttl_hours` / `INVITE_TTL_HOURS`). Subjects of `invite`, `share_created`, `share_link_external` change in `subjects.json` (an override keeps its own). |
| v2.41.0 | `202612270001` `groups.members_see_uploads` (additive: one boolean column with a server default, so the previous release can still insert a group after a Rollback; a rollback past it needs the `alembic stamp` recovery) | - (a minor; `docker-compose.yml` unchanged. **After the update the admin switches "Members see each other's uploads" on for the groups meant to work that way** - it is off for every existing group.) | **Behaviour moves with no stored row:** client-to-client visibility of uploads needs `groups.members_see_uploads` (was: any shared group); employees send to every client and group and find every client (`share.assert_may_send_outbound`; `RECIPIENT_NOT_CONNECTED` is left for a client's secret only, `GROUP_NOT_MEMBER` is no longer emitted); an employee may invite a client into any group; a client's upload takes `sharing.client_upload_retention_days` (30) and no download limit whatever the request says, and its expiry/limit/end are every employee's (`share.may_change_lifetime` / `may_end`); a new account starts with `accounts.default_quota_*_gb` (client 5, staff 0 = none); `is_company_inbox` is out of every API answer (the column stays for a Rollback); `GET /api/groups/recipient-targets` answers a client `[]` and `/api/groups/mine` gives a client `member_count: null`; the share cap is `sharing.create_limit` (60) / `sharing.create_limit_api_token` (600, own bucket). New tunables: those seven plus `sharing.clients_find_all_staff` (false). |
| v2.42.0 | `202612270002` `public_links.slug` (nullable, unique index `uq_public_links_slug`) and `public_links.download_count` (server default 0) - additive, both safe for the previous release's inserts after a Rollback; a rollback past it needs the `alembic stamp` recovery | - (a minor; `docker-compose.yml` unchanged. MariaDB's `max_connections` must cover the pool plus one: the health check opens a connection of its own.) | **`DB_POOL_TIMEOUT_SEC` 30 -> 5** (an exhausted pool answers `503 SERVER_BUSY` + `Retry-After`, not captured in `error_log`); at most `DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW - 5` API requests are inside at once (`middleware/admission.py`, new `REQUEST_QUEUE_WAIT_SEC` 10; the thread limiter is set to the same number, was Starlette's 40) and `dependencies.get_db` is an async generator; `branding.powered_by` (new, true): the public pages show the instance's name at the top and "powered by file:Heron" at the foot; a client's notification preferences no longer list `account_created`, nor `public_link_downloaded` / `share_approved` / `share_rejected` where they cannot apply; new error codes `LINK_NAME_INVALID`, `LINK_NAME_TAKEN`, `SERVER_BUSY` (desktop client texts ship with its next release); the ZIP's `Content-Disposition` name is the subject (the archive's bytes and ETag are unchanged). |
| v2.43.0 | `202612280001` `users.formality` (nullable `String(8)`, no default: the previous release never reads it, so a Rollback is safe; a rollback past it needs the `alembic stamp` recovery) | - (a minor; `docker-compose.yml` unchanged) | **German reads "Sie" on every instance** until an admin switches `branding.informal_default` on ("Address people informally" under Branding); before, most pages and every mail said "du". German dates are numeric (`27.12.2026, 14:30`; Babel `de_DE`, browser `de-DE`). Ops alert mails: subject and headline are a sentence in the admin's language instead of the reason's code (a mail filter on the old subject needs the new wording), the button opens the alert's own page; `server_error` subjects are `error: <what> (<code>)`; a `cron_failed` alert links to Scheduled tasks and a server error to the error log. `/api/admin/crons` items carry `title`. `password_changed` / `totp_enabled` / `lockout_warning` mails show the address (`ip_hint` is the address, not `~geohash`). Notification payloads may carry `_phrases` (recipes; the worded field beside it stays a string). Desktop client texts and its picker ship with client-v1.8.0. |

Per-release admin-facing notes for v2.13.0 and newer are in `RELEASE_NOTES.md`,
one `# file:Heron vX.Y.Z` section each, newest first; older releases live in
`git log` and the published GitHub Releases.
