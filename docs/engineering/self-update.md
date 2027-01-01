# Self-update, release check, maintenance mode

Engineering deep dive, split out of `CLAUDE.md`. The root file keeps a short
summary and points here. Read this before changing the code listed below.

**Code:** `backend/app/services/{maintenance,release_check,release_apply,auto_update}.py`, `backend/app/routers/admin/system.py`, `backend/app/workers/{drain_pending_update,auto_update}.py`, `docker/updater-executor/`, `docker/updater-shim/`

**The in-app updater swaps backend/worker/frontend on every update, and brings
the infra (db, redis, clamav, tusd) to the release only when it can.** Executors
from the pre-update-backup release on fast-forward the host checkout to the
release commit (as its owner, only to the executor image's own `FH_GIT_SHA`) and
recreate the infra services whose definition changed, after an optional DB+Redis
backup (§Ops below). When that is unsafe - dirty or diverged checkout, an override file,
`COMPOSE_FILE`, not a git clone, `updates.infra_sync` off - it SKIPS infra with a
warning naming the manual command, and a compose change to those services keeps
running its old command until someone runs it. v2.12.0's row in `docs/engineering/releases.md` is that shape:
the migration lands, `last_progress_at` stays NULL forever, every reader falls
back to `created_at`, and the upload reaper goes on killing long uploads while
the release notes say it is fixed. Traefik on the host and the `scripts/ops/*`
units (copies) are never covered.

## Maintenance mode + drain-before-update

Pause NEW transfers while in-progress ones finish; defer a self-update until they
drain. Gate `services/maintenance.py`, counters `services/transfer_activity.py`.

- **Flag** kv `maintenance.enabled` (+ `maintenance.message`). `refuse_if_maintenance(db, *, request, kind)` raises `503 MAINTENANCE_MODE`; for `kind="download"` it lets a `utils/http_range.py::is_partial_continuation` through so in-progress + resumable downloads complete - **the exemption requires `was_download_recent(file_id)`**, the serving mark (`docs/engineering/downloads.md`). Wired into uploads (init/direct), tus pre-create, and every files/public download/zip/preview + url-minter. Surfaced via `/api/config-public` for a banner.
- **Active transfers:** downloads = self-healing Redis ZSET (`download_started` on stream start, `download_finished` via `serve_response`/zip BackgroundTask on end, age-prune leaked entries) - **local backend only** (an S3 redirect streams bytes the backend never sees → relies on the cap). Uploads = the `files.state == uploading` definition in `services/upload_liveness.py`.
- **Postpone:** `POST /api/admin/system/update {postpone:true}` sets maintenance + kv `maintenance.pending_update` (deadline = now + `updates.drain_max_wait_min`, default 30) WITHOUT calling `apply()`. Minute cron `workers/drain_pending_update.py` fires `maintenance.apply_pending_update` once drained OR past deadline; it does not double-fire (it clears and COMMITS before handing off). Admin force `/system/update/now` + `/system/update/cancel`. The record's `requested_by_id` is `None` and `origin` is `"auto"` when the automatic updater wrote it; `maintenance.schedule_pending_update` is the ONE writer of the record, for both.
- **A handed-off update's outcome is reported by the drain worker's cheap untracked shell** (`maintenance.report_handoff_outcome`, kv `maintenance.handoff_job` = `{job_id, target_tag, origin}` stored by `apply_pending_update`): once the job file shows a terminal state it writes `update_completed` / `update_failed` (declared since Phase 4, never written before) and alerts admins, once. A postponed or automatic update has nobody watching the dialog, and the next job overwrites the file, so without this a failure or an auto-rollback went unrecorded. A job the file no longer holds is dropped silently; a reporting error never stops the drain.
- **The Update and the Rollback an admin starts from the dialog are reported the same way.** `POST /system/update` stores its job in `maintenance.handoff_job` with `origin: "direct"`; `POST /system/rollback` stores `{job_id, target_tag}` in `maintenance.rollback_job`, and `maintenance.report_rollback_outcome` writes `rollback_completed` / `rollback_failed` and alerts (ops reasons of the same names). Neither was registered: on the reference host the fortnight to 2026-12-13 shows seven `update_triggered` rows and five `update_completed`, and the two rollback events were declared and written by nothing. **A rollback has its OWN key** because the worker that concludes it is the previous release's: one from before this reads `maintenance.handoff_job` and would announce "the postponed update finished"; a key it does not know it leaves alone. A direct update is never skipped for the automatic updater (the skip tag is `origin == "auto"` only), and it holds no gate: `fail_unclaimed_handoff` and the lift both need the hand-off stamp it never writes. Both keys are `_TRANSIENT_SETTING_KEYS`.
- **The tick that reports a terminal state lifts maintenance at once** (`clear_maintenance_after_update`). A job that failed without touching the app (a failed pull or pre-update backup) restarts nothing, and the gate used to stay shut 30 more minutes. A job still `pending` `HANDOFF_STALE_MIN` (30) after the hand-off means no shim is running: `fail_unclaimed_handoff` marks it failed in the job file (`release_apply.fail_if_unclaimed`, under the claim lock), so a shim started later does not run it and Update is no longer refused as in progress; it is reported and lifted like any failure. A claimed job is left to the shim's stuck detector. Any flip of `maintenance.enabled` drops `maintenance.update_handoff_at` (`set_enabled`): kept after an admin switched maintenance off by hand, it let the drain lift maintenance the admin later turned on for a restore (audit 2026-12, B7-05).

## Self-update + release check

- **An update is an UPGRADE: availability is a semver comparison.** `release_check.is_newer` (dev builds keep the old "differs" reading) and `_select_backend_release` takes the HIGHEST eligible version - GitHub lists by creation date, so the old "first match" + `latest != VERSION` offered, and mailed every admin, a DOWNGRADE whenever the cache lagged a manual upgrade or a backport was published after a newer release. `POST /api/admin/system/update` refuses a lower target (`409 DOWNGRADE_REFUSED`); Rollback is the way back because only it restores the schema pointer.
- **Release channels: a tag is a GitHub PRE-release until the owner promotes it.** `server-release.yml` publishes every `vX.Y.Z` as a pre-release and leaves `:latest` alone; `promote-release.yml` (manual) flips the SAME release to a full one and moves `:latest`, so a stable host installs the very images a testing host ran - signed once, never rebuilt, same version number. It refuses a tag that is not a pre-release, one the testing host has run for less than 48 h - counted from the `installed_at` input, which must lie between publication and now - unless `skip_soak` comes with a `reason` (appended to the release body), and one not newer than the current stable release (that would move `:latest` backwards). On `testing`, `cron_schedule` runs the release check at least hourly whatever its schedule (`TESTING_RELEASE_CHECK_MAX_MIN`; a disabled one stays off), so a testing host sees a tag within the hour. The Scheduled tasks page shows and edits the stored schedule (`snapshot().configured`), with a `runs_every_minutes` note for the capped cadence. An instance's channel is `updates.channel` (`UPDATES_CHANNEL`, default `stable`): `_select_backend_release` skips drafts always and pre-releases unless the channel is `testing`, and the highest accepted version wins. `release.latest_prerelease` marks the cached offer so the page can badge it. The channel rides `PUT /api/admin/settings/auto-update` so the existing gate covers it (a change while automatic updates are on needs the password), and a change re-runs the check at once; switching to `stable` first drops a cached pre-release, so an unreachable GitHub cannot leave one on offer. Going back to stable never downgrades: the instance stays on its version until a newer stable release exists. A bad testing release is simply never promoted - the fix ships as the next patch, and stable hosts skip straight to it.
- **The executor's `auto_rollback` waits for the RESOLVED anchor, never `latest`.** A backend reports its baked `FH_VERSION`, so on an install still on `FH_TAG=latest` the self-heal restored the old image and then timed out waiting for "latest", writing "auto-rollback FAILED" about a stack that had recovered. Unresolved anchor = accept any version but the one that failed. The job `action` must be `update` or `rollback`.
- **`release_check.DEFAULT_UPDATES_API_URL` is the ONE default updates URL and must stay the LIST endpoint.** `routers/admin/settings/home_motd_updates.py` kept its own copy, left on `/releases/latest` - and the Updates form prefills its input from that GET, so *opening the page and pressing Save* pinned `updates.api_url` to the one endpoint that can never yield a backend release (`/releases/latest` returns GitHub's newest release whatever its tag, i.e. a `client-v*` one here). The locale `admin_updates.url_placeholder` was a third copy. Pinned by `test_the_two_default_urls_are_one_object` + `test_the_url_placeholder_teaches_the_working_endpoint`. `/releases/latest` stays a supported *fork* override - don't reject it, just never hand it to anyone by default. An operator who already saved the bad URL must retype it; the field is `min_length=1` and cannot be cleared back to the default.
- **`RELEASE_TAG_RE` is `r"v[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"` with NO `^`.** Anchoring is the `fullmatch` at each of the three call sites, so a site reaching for `.match` silently re-accepts `v1.2.3-rc1` - which `html_release_url_for_tag` did. Pinned by `test_all_three_tag_call_sites_anchor_the_same_way`. ASCII digits, at most nine a part: `\d` also matched other scripts' digits, and `int()` raises on a part past 4300 digits. The executor's `_TAG_RE` and the shim's tag checks use the same shape. (`tests/infra/test_deploy_scripts.py` names an anchored form, correctly - that is `deploy.sh`'s own `is_published_tag` guard, a different regex.) Without the filter, GitHub's "latest" is usually a `client-v*` desktop tag.
- **A failed release check says WHICH of THREE failures it was.** "0 releases came back" (upstream fault or misdirected URL) and "releases came back, none tagged `vX.Y.Z`" (filter/fork/pagination) are different diagnoses and `_select_backend_release` returns `None` for both - GitHub's list endpoint has answered **200 with `[]`** for an hour while its own `Link` header advertised eight pages. `_candidates()` separates them; the no-match message carries the count and the newest tag seen.
- **`_describe_upstream_error` exists because `f"{type(e).__name__}: {e}"` is not a message.** **httpx's timeout exceptions stringify to the EMPTY string** unless constructed with one, so the admin version card showed a bare `ReadTimeout: `. The timeout branch names `_HTTP_TIMEOUT_SEC` instead; a status error leads with the code, and a 403 carrying `x-ratelimit-remaining: 0` says so, because that is the whole difference between "wait" and "fix `updates.api_url`". `HTTPStatusError.response` **can be None** - never deref it blind. The SSRF guard's `AppError` is raised INSIDE the try so it reports as `<code>: <message>`; flattened to `AppError: ...` the `URL_BLOCKED` code was lost. Pinned **generically** by `test_every_upstream_error_message_says_something_after_the_colon`, not by a per-class list.
- **`release_check` must never RAISE to report failure.** It signals via `cron_tracker.CRON_FAILED_KEY` in its returned dict, after `_PERSISTENT_FAILURE_TICKS` consecutive **scheduled** failures. `track_cron`'s failure path re-raises and `WorkerSettings.max_tries` is 5, so raising turns one bad tick into five upstream fetches (against a 60/hr-per-IP unauthenticated budget shared with everything else on the host) plus five `cron_failed` audit rows and five `notify_admin_error` enqueues - only the in-app ops_alert is deduped. Manual "Check now" deliberately does NOT move the counter: an operator watching an outage clicks it repeatedly, and those clicks are not evidence. Every field of an upstream answer is untrusted (`_read_release`): only strings within bounds are cached (`body` clipped to 8 KB, `published_at`/`html_url` over 2048 characters dropped), and anything the reader did not foresee is a failed check (`unreadable upstream answer - ...`), never a raise.
- **`track_cron` decides failure by "did it raise?"**, and `run_check` catches its own errors - which is how a permanently broken update check was recorded as a SUCCESSFUL cron run, indefinitely. Any cron that swallows its own errors needs the same `CRON_FAILED_KEY` treatment.
- **Automatic updates (`services/auto_update.py`, off by default) never apply anything themselves.** The daily task `auto_update` (its own `REGISTRY` row, `KIND_DAILY` 03:30) calls `maintenance.schedule_pending_update(..., origin="auto")` and the drain path does the rest - same backup, alerts and outcome report as Postpone. It declines a dev build, anything not `is_newer`, outside `updates.auto_scope` (patch = same major.minor, minor = same major, any), published less than `updates.auto_min_age_hours` ago, a cache older than 48 h, the skipped tag, a job in flight, an existing pending record, and maintenance an operator turned on (the new container would lift it on boot).
- **Turning automatic updates on is step-up gated, and that is why its keys are NOT registry tunables.** An automatic update skips the password every manual one asks for, so `PUT /api/admin/settings/auto-update` runs `verify_password_or_403` whenever the result is ON and anything changed (widening scope or shortening the wait while on counts); turning it off never asks. `/settings/advanced` has no step-up, so a registry key would reopen exactly that hole - `test_the_keys_are_not_registry_tunables` pins it. Config-backup import still writes them, but import is itself password-gated.
- **A new `updates.api_url` turns automatic updates off and drops the release cache.** That URL decides what they install - the version, its publication time (the wait), whether it is a pre-release (the channel) - and `PUT /api/admin/settings/updates` saves it without the password, so a changed URL runs `auto_update.switch_off_for_new_source` (an `updates_settings_changed` row, `reason: updates_api_url_changed`) and `release_check.forget_source` (`latest_*`, `last_success_at`, `source_url`); on again is the gated PUT above. **They install only what the URL configured NOW announced:** every successful check records the URL it read (`release.source_url`), and `auto_update.eligible_target` answers `release_check_stale` unless it equals the configured one - a check still waiting on a forged source when the URL is put back writes after the change cleared the cache.
- **The release page link (`html_url`) is cached, shown and mailed only when it is `https://`** (`release_check._release_page`), and for an `api.github.com` source only under `https://github.com/<owner>/<repo>/releases/` of the repository the URL names; otherwise there is no link. The source is saved without the password, so its answer must not choose where the product's own mail sends every admin.
- **A release whose automatic install did not end `healthy` goes into `updates.auto_skip_tag` and is never retried automatically** (a newer release, or a manual Update, still is). Without it a release that fails its health check would be re-installed and auto-rolled-back every night. The skip tag and `maintenance.handoff_job` are `_TRANSIENT_SETTING_KEYS`: they describe THIS instance's history.

## Ops: deploy, rollback, backups, drills

The deploy and backup half of this section (its introduction, `restore.sh`'s manifest, which half of a fix is live) is in `docs/engineering/deploy-and-backups.md`. The update executor's invariants:

- **Every `docker compose up` in `updater-executor/run.py` passes `--no-deps`.** `up` also brings up a service's `depends_on`, so whenever compose decided db or redis needed recreating, an update restarted the data layer too - and the backend then had to wait on `depends_on: db: service_healthy` for a COLD MariaDB (healthcheck `interval: 10s, retries: 5` over `innodb_initialized`). Measured: **30s** of 5xx with the data layer restarted against **6s** for updates that left db and redis alone. The `compose run` calls already had the flag; only `up` did not. The fix rides `updater-executor:<target_tag>`, which the shim pulls per run, so it applies to the update that INSTALLS it.
- **uvicorn's drain is bounded: `--timeout-graceful-shutdown 5` in the backend CMD (and the dev command).** Unbounded, SIGTERM waits for every open connection, and the SSE streams live 60s by design, so any stop took whatever an open tab's stream had left - 20s in the v2.19.0 update's data-layer stop, 58s measured with one stream - and Docker's SIGKILL came first anyway. It must stay under Docker's 10s default grace and the executor's `APP_STOP_TIMEOUT_SEC` (10, was 30; the ceiling for an OLD backend without the flag); `test_uvicorn_bounds_its_drain_under_every_stop_grace` pins all three. The lifespan has nothing after `yield`, so cancelling at 5s loses nothing a SIGKILL kept.
- **Every 5xx in an update window is the PROXY's, not the app's.** `error_log` has ZERO rows in those windows while capturing every other 500, so the capture path works and the app simply was not running; Traefik's own 500 body is the 21-byte `Internal Server Error`. Status alone does not tell you which layer answered: check for an `error_log` row and the body size.
- **Infra sync: `INFRA_SYNC_ORDER` is a SEPARATE constant from `SERVICES`** (pinned exactly by `test_the_shim_is_deliberately_not_recreated`, now anchored `^SERVICES = `). Infra `up` is `--no-deps --force-recreate --pull never`, one service at a time, each gated on its own healthcheck (budget from the healthcheck, floored per service; redis also waits for DBSIZE to be an integer). Backend and worker are stopped with RAW `docker stop` only when db or redis is recreated - `compose stop/start` may cascade. A db/redis failure restarts the old app and fails the job BEFORE `write_current_tag`; clamav/tusd failing is a warning. Infra is never rolled back: MariaDB and Redis majors cannot go back in place.
- **clamav and tusd are recreated AFTER the new app is verified, never while it is stopped** (`sync_remaining_infra`, phase `syncing_services`, status still `restarting`). Neither serves a request and their failure only warns, so waiting on them inside the data-layer stop was pure downtime - 22s of clamav healthcheck in the v2.19.0 update, minutes on a clamav first start. New backend + old tusd is the compatible direction (the backend handles every hook); a failed app start auto-rolls back without touching either.
- **"Changed" is decided by the executor, never by compose's config hash** (it already differs between host- and executor-created containers for identical definitions - see `docs/engineering/deploy-and-backups.md` §Deploy + rollback). A service changes on image drift (running `.Config.Image` vs the release's, normalised), a running container whose `CapDrop`/`CapAdd`/`ReadonlyRootfs`/`SecurityOpt` differ from the release's (`_runtime_drift` - the file diff below cannot see a container created from an older file than the checkout holds, which is how v2.29.0 left tusd on default capabilities on a checkout already at the tag), a before/after `compose config --format json` diff from one binary in one run, or a bind-mounted checkout file touched by the fast-forward (initdb scripts exempt). The config JSON carries every `.env` secret: `_compose_config` never logs it or compose's stderr (pinned).
- **`plan_infra` is READ-ONLY and the backup comes before any host change.** Order: plan → pull app + infra images → backup (fails = job fails, nothing changed) → prune → ff → db/redis → tag/rollback file → app `up` → verify → clamav/tusd → `healthy` → shim. A release compose that does not resolve against the host's `.env` skips infra WITHOUT the ff, or the ff'd file would also break the app `up` and the auto-rollback. A checkout AHEAD of the tag syncs from itself only while `git diff tag HEAD -- docker-compose.yml <mounts>` is empty - never unreleased infra.
- **The executor writes only statuses every older shim, backend and SPA know**; detail goes in the job's `phase`, `backup_dir` and `warnings` fields (the shim's `jq '. + {}'` keeps them). The shim supervising an update is the PREVIOUS release's, so a new status would hit its `*)` arm and, after exit, be overwritten as a crash. Pinned: every `status="…"` literal in run.py has a case arm in shim.sh.
- **The executor's option defaults protect the update that installs it.** That update's job comes from the OLD backend with no `options`, so `_OPTION_DEFAULTS` must stay `infra_sync=True, backup_on_db_change=True` - that is what backs up before the first MariaDB upgrade. Bounds are duplicated in the registry and pinned equal (`test_the_retention_bounds_match_the_executors`). The Update-dialog checkbox only exists from the release AFTER, and rollbacks run the older executor, which ignores options.
- **A release's compose app sections must run the PREVIOUS app release too.** After an infra sync the checkout is at the new tag, and auto-rollback (and Rollback) move only app images, against that compose file and the new infra.
- **A rollback runs the previous release on the newer release's rows.** A notification category may be added without a migration and stays rollback-safe because the three category columns (`notifications`, both notification-preference tables) are `LenientEnum` (`models/notification.py`): a known value loads as the enum, an unknown one as the raw string. Every reader of `.category` must cope with a str: filter queries to `list(NotificationCategory)` (`of_a_known_category` for the bell and the SSE replay, `_known_category` in the config export). Do not go back to `SAEnum` there: it raises LookupError on load, and one row from a newer release broke every read of that user's notifications after a rollback (audit 2026-12, B8-04).
- **Pre-update backups live in `backups/pre-update/<stamp>_<from>-to-<to>/`** (db.sql, redis.rdb, KIND, manifest.txt), invisible to backup.sh's keep-7 (counts `backups/*/` with a manifest), the drill (`backups/20*`) and restic. 0700/0600 and chowned to the owner of `backups/` - the executor is root and backup.sh's host user must be able to delete them. Retention runs on each update and never deletes the newest. The dump password travels as `MYSQL_PWD` env, never argv.

## What the updater trusts (audit 2026-10-30)

The shim runs as root with the host docker socket and spawns the executor with
the socket, the host checkout (`/workspace`) and the state dir (`/state`)
mounted. Two inputs reach that privileged side, and both are treated as hostile:

- **`/state` = `data/updater/`, owned by uid 1000, mounted read-write into the
  backend AND the worker.** Any code execution in the web app writes every byte
  of it. So: every executor read of a file there is `O_NOFOLLOW` and requires a
  regular file (`_read_json`), every write is a randomly named `O_EXCL` temp in
  the same directory plus `os.replace` (`_replace_file`), and there is NO
  in-place fallback - a lost progress line is cheaper than a root write through
  a path the backend chose. Before this, the temp name was predictable
  (`.current_job.json.tmp`), written with `write_text` (follows a symlink), and
  a failure wrote `STATE_FILE` in place: a planted symlink could redirect a root
  write into the operator's checkout (the uid-1000 operator runs `scripts/*.sh`
  from it, and is in the `docker` group). Pinned by `test_no_executor_write_
  goes_through_a_path_the_backend_can_plant` and the symlink tests beside it.
  **The shim writes `/state` the same way** (`write_state`): a random 96-bit
  temp name, opened ONCE by a `set -C` (noclobber) redirect that jq writes
  through, then `mv`. `mktemp` and then a `>` by name reopened it after a fork,
  long enough for the backend to swap in a symlink. noclobber refuses only a
  regular file or a dangling link at the name (bash adds `O_EXCL` only when
  `stat()` fails, so a link to a FIFO or a device is followed); what keeps a
  link away is that the backend cannot know the name, so it must stay random.
  `umask 022` makes it 0644 for the backend - a `chmod` by name would follow a
  swapped-in link.
- **The registry.** Images are pulled from `ghcr.io/<GHCR_OWNER>/` by tag, and
  until v2.29.0 nothing checked who built them: a registry account, a leaked
  `write:packages` token or a compromised Actions run could ship an image that
  runs as root with the socket on every instance at its next update.
  `server-release.yml` now signs every image it publishes (cosign, keyless,
  `id-token: write` on the `build` job only; the boot-smoked backend is signed
  after its push by the digest the registry assigned). The signing certificate
  names the workflow and ref: `https://github.com/<owner>/fileHeron/.github/
  workflows/server-release.yml@refs/tags/vX.Y.Z`, issuer
  `https://token.actions.githubusercontent.com`. Signatures attach to the
  DIGEST, so `promote-release.yml`'s re-tag of `:latest` needs none; a `workflow_dispatch` run
  signs under `refs/heads/<branch>`, which the verifiers reject by design.

**The shim is the enforcement point**, because it alone decides which executor
image runs - the executor's own re-validation cannot protect against a job that
selects an OLDER executor, which is why it never does (a rollback runs the
running release's executor, below). For a pending job, in order, each failing
the job with the hand fix in the message:

1. tag shape (`case` by character set, then `[[ =~ ]]`); `action` ∈
   {update, rollback};
2. the running version, from `docker inspect <project>-backend`'s
   `org.opencontainers.image.version` label (the baked `FH_VERSION`) - never
   from the job file. `0.0.0-dev` / no container = unknown: the downgrade check
   is skipped with a WARN, and nothing is recorded;
3. **update:** `version_lt target running` → `downgrade refused`. A redeploy of
   the running version passes (`version_lt` is strict);
4. **rollback:** when `/private/rollback_target.json` exists, the target must
   equal its `tag` → else `rollback refused`, naming both and the hand fix
   (remove the file as root). No record → WARN, the job's target stands;
5. `cosign verify --certificate-oidc-issuer … --certificate-identity
   https://github.com/<GHCR_OWNER>/fileHeron/.github/workflows/server-release.yml@refs/tags/<tag>
   <executor image by tag>` → the manifest digest from the JSON; `docker pull`
   AND `docker run` by `<repo>@sha256:<digest>`, so what runs is what was
   verified even if the tag moves in between. The identity is the EXACT one of
   the tag the image is pulled as (`verify_image <image> <tag>`): GHCR tags are
   mutable, and while any release tag passed, an older signed image re-tagged
   as a newer release verified. A fork's `SHIM_SIGNER_IDENTITY_RE` goes in as
   `--certificate-identity-regexp`, and a verified signature's subject must
   then still end in `@refs/tags/<tag>`. **Unsigned is
   allowed in exactly one case:** a rollback whose target is the recorded one
   (releases before v2.29.0 are unsigned). `SHIM_REQUIRE_SIGNATURE=false` skips
   the check with a WARN on startup and on every job.

**The executor acts on the job the shim validated, and enforces the shim's
rules itself** (audit 2026-11-19). The shim blocks on cosign and the pull after
its checks, while the backend can still rewrite `/state/current_job.json`, and
the executor used to re-read it and check only the tag's SHAPE: a swapped tag
or `action` got a verified executor to deploy an older signed release - the
downgrade refusal and the rollback binding both bypassed. Three layers now:

1. **Hand-over.** The shim passes `EXECUTOR_JOB_ID` / `EXECUTOR_TARGET_TAG` /
   `EXECUTOR_ACTION`; `run.py::main` refuses a job file that reads differently
   under the shim's own jq defaults (`_job_as_the_shim_reads_it`) and acts on
   the env values. No env = an older shim.
2. **The executor's own copy of the rules** (`_refused_by_the_shims_rules`):
   an update below the running version is refused (the version from the
   daemon's image label via `_daemon_backend_version`, never the job file or
   `/api/health`), and a rollback must match the shim's private record, which
   the executor reads at `WORKSPACE/data/updater-private/rollback_target.json`
   (it mounts the whole checkout; the backend mounts none of it). This is what
   covers the update that INSTALLS this executor: the previous shim supervises
   it and passes no env.
3. **The newer executor runs the job.** A rollback runs the RUNNING release's
   executor, not the target's (`executor_tag` in shim.sh): the target's is
   older and may predate 1 and 2. The running release's executor knows how to
   restore its predecessor - its auto-rollback does exactly that after every
   failed update. If it is itself broken, `scripts/rollback.sh` is the way
   back by hand. Two exceptions keep the target's executor, as before: an
   unknown running version (dev build), and a target older than image signing
   (`FIRST_SIGNED_RELEASE`, v2.29.0) - the newer executor would refuse its
   unsigned app images, and the bound unsigned escape hatch exists for exactly
   that target.

Pinned by `tests/infra/test_updater_job_handover.py`. What remains is an
instance still on a shim from before this release: its rollbacks run the old
executor - install this release and the window is gone from then on.

**The private record** (`/private` = `data/updater-private/`, a bind mount on
the shim only; the daemon creates it root:root when absent, which is the one
`data/` dir that must NOT be uid 1000; `.gitignore`d, no `.gitkeep`). It is
written in two steps because the executor recreates the shim as its LAST step,
so the shim that claimed a job rarely sees its `docker run` return: at claim
time `claim.json {id, running}`; in the poll loop's terminal arm, `healthy` with
`claim.id == state.id` promotes `running` to `rollback_target.json {tag}` and
removes the claim; `failed`/`rolled_back` only remove it. After a successful
ROLLBACK the record is the version just left, matching the public file's
semantics. The executor writes the public `rollback_target.json` only as the
job turns `healthy`, the moment the shim promotes its private record. Written
before the restart, an update that rolled itself back left it naming the
running version while the private record kept the older one: the page offered
a Rollback the shim refuses. `/system/update-status` and `/system/rollback`
treat a record naming the running version as none (`409 NO_ROLLBACK_TARGET`;
audit 2026-12, B7-04). A shim recreated from an older compose file (a checkout the executor
could not fast-forward) has no `/private`: it logs that once and binds nothing.

**The shim proves its two host paths before it starts the executor**
(`host_paths_are_this_install`): it writes a random mark into its own `/state`
and runs the verified executor image, for its `/bin/sh` only (no network,
read-only root, `DAC_READ_SEARCH` alone, both paths mounted read-only), to see
that mark under `UPDATER_HOST_STATE` and under
`UPDATER_HOST_WORKSPACE/data/updater`, beside a `docker-compose.yml`. A mismatch
fails the job with both settings named, and nothing else runs. `.env.example`
shipped the two as `/opt/fileHeron` until 2026-12, so an install made by hand
elsewhere ran its updates against a directory `docker run -v` had created
empty, or against another install living there; the example now leaves them
empty (compose falls back to the directory it is started from) and the shim's
mounts are `--mount type=bind`, which refuses a missing source where `-v`
creates it root-owned. The mark, not a comparison of path strings: it holds
across symlinks.

**The executor verifies what it deploys** (`pull_verified`): for every
`IMAGES_TO_PULL` ref, `verify_image_signature` → `docker pull <repo>@<digest>`
→ `docker tag <repo>@<digest> <ref>`, so the `compose up` (pull policy
`missing`) runs exactly the verified image. Any failure fails the job before
anything on the host changes. Each image must carry the identity of its OWN
tag: cosign checks the exact `server-release.yml@refs/tags/<tag>` identity
(`_release_identity`, following `GHCR_OWNER`), or with a fork's regexp the
regexp together with `--certificate-github-workflow-ref refs/tags/<tag>`, so
one certificate has to satisfy both; a ref that is not a release tag cannot be
bound and fails. **Nothing but the digest is read from cosign's answer**: a
fork's tag used to be read from `.optional.Subject` there, which cosign 3.1
leaves empty (`"optional": {}`), so every fork update was refused, and
`install.sh` / `deploy.sh`, which read the release from it for every image,
could install nothing (2026-12). The stand-in cosign of every test answers
without a subject for that reason. The regexp and the opt-out arrive from
the shim as `EXECUTOR_SIGNER_IDENTITY_RE` / `EXECUTOR_REQUIRE_SIGNATURE`; an
older shim always passes its any-tag default, which `_custom_identity_re`
treats as no override. Infra images (mariadb, redis, clamav,
tusd) are not checked for a signature: `docker-compose.yml` pins them
`tag@sha256:` so a rebuild lands only as a commit (tusd's is our own build,
`docker/tusd/Dockerfile`, and carries no release tag), and `_running_matches_pinned_digest`
keeps `plan_infra` from recreating a container whose image already IS the
pinned digest (`.Config.Image` differs for every container created before the
pins). On the reference host on 2026-10-30 three of the four running builds
were OLDER than the pinned ones, so the update that lands the pins recreates
db, redis and clamav, with the forced backup.

**Capabilities.** The socket makes both containers root-equivalent by design;
dropping capabilities is defence in depth against a bug in them (the symlink
class above was exactly such a bug). Shim (compose): `cap_drop: [ALL]`,
`cap_add: [DAC_OVERRIDE]` (the `/state` dir is uid 1000, 0775 - root without it
cannot create a file there), `read_only: true`, `tmpfs: [/tmp]`, `HOME=/tmp`
(the docker CLI's context store and cosign's TUF cache), `pids_limit: 64`,
`mem_limit` 256m (cosign). Executor (`docker run` in shim.sh): `--security-opt
no-new-privileges --cap-drop ALL --cap-add CHOWN,DAC_OVERRIDE,DAC_READ_SEARCH,
FOWNER,SETUID,SETGID --pids-limit 256 --memory 512m` - CHOWN for the backups it
hands to the checkout's owner, DAC_* to write the uid-1000 state dir and the
operator's checkout as root, FOWNER to `chmod` the operator-owned `backups/`,
SETUID/SETGID for `_git(user=owner)`. A missing capability shows as a
`PermissionError` in the job log: add that capability, never drop the set.

**`.env` is rewritten atomically** (`write_current_tag`): `.env` holds
`JWT_SECRET` - the root of every Fernet key - and is deliberately absent from
the backups, so a truncate-then-write was one crash away from an instance
nobody can recover. The temp file lands beside the TARGET of a symlinked
`.env` (an operator may keep theirs elsewhere; `/workspace` is theirs, so
following their link is fine), with the target's mode and owner, and
`os.replace` swaps it in. Not a regular file → the job fails.

**Transition.** The update TO v2.29.0 is supervised by the OLD shim (no
verification) and runs the NEW executor, which verifies the app images (signed
from v2.29.0 on). From then on the new shim verifies the executor. The first
rollback from v2.29.0 targets an unsigned executor (v2.28.0) and has no
private record yet (the installing job was claimed by the old shim): it is
WARNED, not refused. Forks: `SHIM_REQUIRE_SIGNATURE=false` or their own
`SHIM_SIGNER_IDENTITY_RE`, both plain `.env` variables.

**Accepted residual #9** (`decisions.md`): `alembic_head` in the public
`rollback_target.json` stays backend-writable; it only feeds `alembic stamp`.
