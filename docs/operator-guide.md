# Operator guide

Part of the [file:Heron](../README.md) documentation.

Audience: whoever runs the server. Linux host, Docker + Compose, and a reverse proxy of
your choice on the host for HTTPS (not in compose).

## System requirements

- A Linux server with an **x86-64 (Intel/AMD) processor**. The published images are built
  for `linux/amd64` only; `install.sh` stops on ARM and other processors.
- `git` and `openssl` on the host (the install directory is a git clone, see below).
- Linux host with Docker Engine ≥ 24 and **Docker Compose ≥ 2.24**. The
  compose file uses the long-form `env_file:` with `required: false`, which
  older Compose v2 releases reject outright - so "Compose v2" was not a
  sufficient requirement and an operator on 2.20 met the documented floor and
  still could not start the stack (audit 2026-07-30).
- ~2 GB RAM minimum (clamd holds ~1.5 GB of signatures in memory).
- Disk: ~500 MB for images + signatures + DB; the rest is uploads.
- Outbound HTTPS for ClamAV `freshclam` updates and HIBP checks, and to Docker Hub, the
  Alpine package mirror and Sigstore for the image signature check of `install.sh` and
  `scripts/deploy.sh`.
- `rsync` 3.1.3 or newer on the host for `scripts/backup.sh` (`apt install rsync`).

## First install

**With the installer** (recommended). As a user who may run `docker`:

```bash
curl -fsSLO https://raw.githubusercontent.com/phoen-ix/fileHeron/main/install.sh
bash install.sh --url=https://files.example.com --dir="$HOME/fileHeron"
```

`--url` is the address people will open; `--dir` is where the install lives (default
`/opt/fileHeron`, which usually needs root to create). The installer:

1. checks the newest stable release's image signatures (nothing is pulled before that),
2. clones the repository into the directory at that release's tag,
3. writes `.env` with generated secrets, production settings, the release it installed and
   the compose project name it used,
4. starts the stack on `127.0.0.1` and prints the address of the setup wizard:

```
  fileHeron vX.Y.Z is starting.

  Once the backend is healthy (typically ~30s), visit:
    https://files.example.com/setup?token=...

  Installed in /home/you/fileHeron as compose project 'fileheron'.
```

Then put your reverse proxy in front ([Behind a reverse proxy](#behind-a-reverse-proxy))
and open that address to create the first admin. Run from inside an existing clone
(`./install.sh --url=...`), the installer installs into that clone.

**The install directory is a git clone and must stay one.** The in-app updater moves it to
each release's tag, which is how changes to `docker-compose.yml` (a new database or
ClamAV version, a changed setting) reach your server. A copy without `.git`, or a ZIP
download, runs but stops receiving those.

**A second install on the same server** needs its own compose project name and ports,
otherwise it would take over the first one's containers; the installer refuses that. The
name is derived from the directory, or set it for the run:
`COMPOSE_PROJECT_NAME=fileheron-test APP_FRONTEND_PORT=8081 APP_BACKEND_PORT=8001 bash install.sh --url=... --dir=...`.

**By hand**, without the installer:

```bash
git clone https://github.com/phoen-ix/fileHeron.git && cd fileHeron
git checkout vX.Y.Z                     # a release tag, never main
cp .env.example .env                    # then set FH_TAG=vX.Y.Z and APP_URL in it
```

`docker compose up -d` below checks no image signature; `install.sh` checks them,
checks out the release tag and pins `FH_TAG` for you.

Rotate **at minimum** these secrets - the stack refuses to start with placeholders in
production:

| Variable | Purpose | Generate with |
|---|---|---|
| `DB_PASSWORD` + `DB_ROOT_PASSWORD` | MariaDB app + root | `openssl rand -hex 24` |
| `JWT_SECRET` | JWT-HS256 + various HMACs | `openssl rand -hex 32` |
| `TUS_HOOK_SECRET` | HMAC for tusd ↔ backend hooks | `openssl rand -hex 32` |

Then either set `ADMIN_BOOTSTRAP_EMAIL` (and optionally `ADMIN_BOOTSTRAP_PASSWORD`) to
bootstrap an admin on first run, or use the `/setup` web wizard. The wizard is anonymous
until the first admin exists, so set `SETUP_TOKEN` (`openssl rand -hex 32`) before the
instance is reachable and open `/setup?token=<SETUP_TOKEN>`: without the token the wizard
refuses, and nobody who finds the fresh instance first can claim it. `install.sh` does this
for you and prints the URL. Then:

```bash
docker compose up -d
docker compose ps                       # healthy in ~45s (clamd warmup is slowest)
curl http://127.0.0.1:8000/api/health
```

## Compose ports

Everything binds to **127.0.0.1**; no service is publicly exposed - the reverse proxy on
the host terminates TLS and forwards to one port.

- `127.0.0.1:${APP_FRONTEND_PORT}` (default 8080) → the web container: the web app, the
  API (`/api`) and resumable uploads (`/uploads`). **This is the port to proxy to.**
- `127.0.0.1:${APP_BACKEND_PORT}` (default 8000) → FastAPI directly, for health checks and
  scripts on the host.

## Behind a reverse proxy

Any reverse proxy works. It needs one site with these five properties:

1. **Everything goes to the web container's port** (`127.0.0.1:8080` by default). It
   serves the web app and passes `/api` and `/uploads` on itself.
2. **The original host name is passed on unchanged**, port included if you use one.
3. **`X-Forwarded-For` carries the visitor's address, set by your proxy** - overwritten,
   never appended to what the visitor sent - and `X-Forwarded-Proto` says `https`. The
   audit log, the sign-in limits and the scan guard all read that address.
4. **No limit on the size of a request**, and
5. **requests are not buffered**: an upload is streamed through in 8 MB parts, and files
   may be 30 GB.

Three tested examples for `files.example.com`:

**Caddy** (`Caddyfile`) - its defaults meet all five, and it fetches the certificate:

```
files.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

**nginx** (inside your `server { listen 443 ssl; server_name files.example.com; ... }`):

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 0;
    proxy_request_buffering off;
}
```

With nginx's defaults (`$host`, a 1 MB body limit, buffering on) small uploads work and
large ones fail, which is easy to miss in a first test.

**Traefik** - a sample is in the block below; `docker/traefik/README.md` has the full host
configuration.

**Before going live, upload one file larger than 100 MB through the proxy** and download
it again. Files above 100 MB take the resumable path, which is the one a proxy setting
breaks.

### Traefik on the host

<details>
<summary>Sample static + dynamic config</summary>

```yaml
# traefik.yml (static)
entryPoints:
  websecure:
    address: ":443"
certificatesResolvers:
  acme:
    acme:
      email: ops@example.com
      storage: /etc/traefik/acme.json
      tlsChallenge: {}
providers:
  file:
    filename: /etc/traefik/dynamic.yml
```

```yaml
# dynamic.yml - routes + the internal-deny rule
http:
  routers:
    fileheron-spa:
      rule: "Host(`files.example.com`)"
      service: fileheron-frontend
      entryPoints: [websecure]
      tls: { certResolver: acme }
    fileheron-api:
      rule: "Host(`files.example.com`) && PathPrefix(`/api`) && !PathPrefix(`/api/internal`)"
      service: fileheron-backend
      entryPoints: [websecure]
      tls: { certResolver: acme }
  services:
    fileheron-backend:
      loadBalancer:
        servers: [{ url: "http://127.0.0.1:8000" }]
    fileheron-frontend:
      loadBalancer:
        servers: [{ url: "http://127.0.0.1:8080" }]
```

</details>

The `!PathPrefix(/api/internal)` clause is defence-in-depth for
`/api/internal/tus-hooks` (HMAC-signed and network-isolated). Traefik **must overwrite,
not append**, client-supplied `X-Forwarded-For`, and you must **not** set
`forwardedHeaders.trustedIPs`/`insecure` on the public entrypoint - the backend trusts
the leftmost XFF for audit/rate-limit IPs.

## Production hardening checklist

`install.sh` produces a production-ready `.env` (keeps `ENVIRONMENT=production`, which
`.env.example` ships and compose requires, sets `COOKIE_SECURE=true`, derives `WEBAUTHN_RP_ID`, blanks the dev test account). If you
write `.env` by hand, confirm each of these before going live:

- **`ENVIRONMENT=production`** - forces secure cookies, disables `/docs` +
  `/openapi.json`, enables HSTS, and turns the secret/`AV_SKIP` placeholder checks
  into fatal boot errors (an unrecognised value aborts boot).
- **Strong unique secrets** - `JWT_SECRET`, `TUS_HOOK_SECRET`, `DB_PASSWORD`,
  `DB_ROOT_PASSWORD` (each >= 32 chars; production refuses placeholder values).
  `install.sh` generates these with `openssl rand -hex 32`.
- **`WEBAUTHN_RP_ID`** = your exact public host (no scheme/port), or passkeys break.
- **`AV_SKIP=false`** - the ClamAV upload-scan gate (fatal if `true` in production).
- **No dev test account** - leave `TEST_ACCOUNT_*` blank (only seeded outside production).
- **Reverse proxy** - terminate TLS at Traefik (or equivalent); it MUST overwrite,
  not append, `X-Forwarded-For`, and the backend/tusd ports stay bound to
  `127.0.0.1` (never exposed publicly). See [Behind a reverse proxy](#behind-a-reverse-proxy).
- **Defense-in-depth (recommended)** - set `METRICS_BEARER_TOKEN` (else `/api/metrics`
  is disabled). The internal hook surface is already restricted to tusd:
  `TUS_HOOK_ALLOWED_IPS` defaults to `tusd`, the service name, resolved on every
  hook. Leave it empty; never set tusd's address, which changes when its
  container is recreated.
- **Backups + drills** - enable the nightly backup timer + weekly restore drill
  (see [Backups](#backups)).
- **`CSP_ENFORCE=true`** (local storage) - the SPA's Content-Security-Policy is only
  *reported* by default: a violation lands in **Admin → Error log** with source `csp`
  and nothing is blocked. Once that log has stayed free of `csp` rows over normal use,
  set `CSP_ENFORCE=true` in `.env` and recreate the frontend
  (`docker compose up -d frontend`); `curl -sI https://<host>/` then shows
  `content-security-policy` instead of `content-security-policy-report-only`. Leave it
  off on the S3 storage backend: previews and downloads there redirect to a presigned
  bucket URL, which the policy does not allow.

The runtime applies `no-new-privileges` to every container and drops **all Linux
capabilities** from each, adding back only what the image's root phase needs to
start - listed with the reason next to each one in `docker-compose.yml` (backend,
worker and tusd never run as root and get nothing back). The app images are pinned
by the release tag (`FH_TAG`); the in-app updater, `install.sh` and `scripts/deploy.sh`
verify their signatures before running them ([What the updater trusts](#upgrades)),
and the database, Redis, ClamAV and tusd images are pinned by digest;
Argon2id + HIBP guard passwords.

## Storage layout

```
./data/
├── db/           # MariaDB datadir (bind-mounted)
├── valkey/       # Valkey AOF + RDB (the `redis` service runs Valkey)
├── uploads/      # tusd working dir; partial uploads
├── files/        # finalized uploads (yyyy/mm/{file-uuid}.bin)
└── quarantine/   # ClamAV-flagged files
```

`uploads/`, `files/`, `quarantine/` must share one filesystem (finalize is
`shutil.move`). `data/{uploads,quarantine,files,updater}` must stay UID-1000-owned (a
committed `.gitkeep` per dir + `install.sh` keep them so); if a bind-mount source is
missing when compose starts, the root daemon recreates it `root:root` and UID 1000 can
no longer write.

`data/valkey/` holds only working state: the ARQ job queue, rate-limit and lockout
windows, the quota counters (seeded again from the database on first use) and SSE
pubsub. A queued mail is in it with its full text until it has been sent (up to
v2.37.2 for an hour longer), so treat `redis.rdb` in a backup like `db.sql`:
owner-only, and encrypted wherever it is copied. Up to v2.34.0 the `redis` service ran Redis on `data/redis/`. Valkey loads an
RDB written by Redis 7.4 or newer only under `rdb-version-check relaxed`, so the first
release on Valkey starts on an empty `data/valkey/`: jobs still queued at that moment
are dropped and rate-limit windows start over; nothing in the database or `data/files/`
is touched. The pre-update backup still holds the last Redis snapshot (`redis.rdb`),
which `scripts/restore.sh` loads with `relaxed`. Once the stack runs on Valkey,
`data/redis/` (uid 999) is no longer read: `sudo rm -rf data/redis`.

Valkey logs `WARNING Memory overcommit must be enabled!` at every start on a host whose
`vm.overcommit_memory` is `0`, the kernel default. It concerns the fork Valkey makes for
each background save: with memory tight the kernel may refuse the fork, the save fails,
and Valkey then refuses writes until a save succeeds (`stop-writes-on-bgsave-error`, on by
default). The dataset here is small, so on a host with memory to spare it stays a
warning. To remove it, set the sysctl on the host - it cannot be set from inside the
container, and it is host-wide: it changes how every process there may allocate, so
file:Heron does not set it for you.

```bash
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-valkey-overcommit.conf
sudo sysctl --system
```

### Storage backend (`STORAGE_BACKEND`)

Default `local`. Set `STORAGE_BACKEND=s3` for any S3-compatible store (AWS, MinIO, …)
via `S3_BUCKET` / `S3_REGION` / `S3_ENDPOINT_URL` / `S3_ACCESS_KEY_ID` /
`S3_SECRET_ACCESS_KEY` / `S3_KEY_PREFIX`.

<details>
<summary>S3 behaviour + caveats</summary>

- Uploads stream to the bucket (multipart for large files); downloads **307-redirect to a presigned URL** (app does auth + the single budget decrement first); AV scans via clamd **INSTREAM**; quarantine is a server-side key-prefix copy.
- **Pick the backend at install time** - switching local↔s3 with existing data isn't automatic (an operator script copies bytes + rewrites `files.storage_path`). `uploads/` (tusd staging) always stays local.
- Bucket durability/versioning is your responsibility; `scripts/backup.sh` only copies local `./data/files`. Allow `s3:ListBucket` in the bucket policy: a ZIP download lists the bucket to check a share's files at once; without it each file costs one HEAD request and the backend logs a warning once. INSTREAM is bounded by clamd `StreamMaxLength` (raise it for large files; a file over that limit but under clamd's ~2 GiB ceiling scans as `error` and is not served). Files past the ceiling are not streamed to clamd at all - they are served flagged `av_unscanned`, since no verdict is obtainable. The low-disk guard is a no-op on s3. At-rest encryption is your bucket's SSE - or file:Heron's own, which also keeps the contents from the bucket's operator ([Encryption at rest](#encryption-at-rest)).

</details>

## Encryption at rest

Off by default. Turn it on at **Admin › Security & audit › Encryption at rest**:
tick that you have a safe copy of `.env`, then confirm with your password.

**What it does.** Every file is stored encrypted (AES-256-GCM in 1 MiB chunks,
a fresh key per file, wrapped by a key derived from `JWT_SECRET`). A new upload
is encrypted right after its virus scan and before anyone is told it is there;
until then it answers "scan in progress", as before. Files already stored are
encrypted in the background by the scheduled task `encrypt_existing_files`, a
few at a time; the unencrypted copy is deleted an hour later (a download that
is still reading it finishes). Inbound mail attachments are stored encrypted
from the start. Downloads, previews, resumes, the desktop client and ZIP
archives work exactly as before.

**What it protects:** file contents in backups, restic copies, disk images,
a stolen disk, and the S3 bucket. **What it does not:** anyone who controls
the server - the key lives beside the files. Also not covered: tusd's staging
copy while an upload is in progress, and the disk blocks of a deleted
unencrypted copy. On a **versioned** bucket, replaced unencrypted objects stay
as noncurrent versions until a lifecycle rule removes them.

> **Backups restore encrypted files only together with `.env`.** The archives
> hold ciphertext; the key comes from `JWT_SECRET`, which backups deliberately
> do not contain. A restore without it brings back the database and not one
> encrypted file. `scripts/restore_validate.py` decrypts a sample and fails
> loudly when the key does not match.

**Turning it off** (also password-gated) stops encrypting new uploads; files
already encrypted stay encrypted and keep working. A file that fails to encrypt
is stored unencrypted for now (audited `file_encryption_deferred`) and the
background task tries it again; after three failures it is set aside for a day
(`file_encryption_failed`, **Try them again** on the page).

**Rolling back** to a release from before encryption at rest is refused while
encrypted files exist - that release would serve them as noise. Decrypt first:

```bash
docker compose exec backend python scripts/decrypt_files_at_rest.py --turn-off --purge-now
```

It refuses while encryption is on (unless `--turn-off`), waits for a running
background pass, needs free space for one file at a time, and is safe to re-run.

## Backups

```bash
./scripts/backup.sh
# → ./backups/<YYYY-MM-DD_HHMMSS>/{db.sql, redis.rdb, files/, quarantine/, files.index, quarantine.index, manifest.txt}
```

`files/` and `quarantine/` are copies of `data/files` and `data/quarantine` made with
`rsync --link-dest` against the previous backup: a file unchanged since then is a hard
link to the same bytes, so the seven kept nights cost one copy of the store plus what
changed, and a night copies only new files. The database and Redis are dumped in full
every night. `files.index` and `quarantine.index` hold every file's sha256 and
`manifest.txt` hashes them; `restore.sh` and the drill check every file against them.
**The host needs `rsync` 3.1.3 or newer** (`apt install rsync`); the backup fails
without it. The first run after upgrading copies and hashes the whole store once, which
needs the 6 h limit of the current unit (re-copy it, below). Never edit a file inside a backup in place: it is the same inode in every night
that links it. Backups taken before v2.37.0 (`files.tar.gz` + `quarantine.tar.gz`) still
restore and drill.

> **Back up `.env` separately - the backup does not contain it, and a restore
> without it is unrecoverable.**
>
> Every encrypted field in the database - TOTP secrets, OIDC client secrets,
> SMTP/IMAP passwords, public-link tokens, webhook secrets - is encrypted under
> a key derived from `JWT_SECRET`. Restore onto a host with a different one and
> all of those rows come back **intact and permanently unreadable**: every 2FA
> user locked out, SSO dead, outbound mail dead. Row counts, checksums and the
> restore script's own output all look correct, because the data is there - it
> just cannot be decrypted, and nothing can recover it.
>
> Secrets are kept out of `./backups` deliberately: it is a plain directory,
> frequently synced onward. Keep `.env` in your password manager or secret
> store, and re-save it whenever you rotate `JWT_SECRET`.
> `scripts/restore_validate.py` samples those fields and fails loudly on a key
> mismatch - but only once you are already on the new host, which is too late to
> go and fetch the old key.
>
> The weekly restore drill cannot catch this: it restores on the same host,
> reading the same `.env`.
>
> With [encryption at rest](#encryption-at-rest) on, the same goes for every
> encrypted **file** in `files/` and `quarantine/`.

With `BACKUP_RESTIC_REPO` + `BACKUP_RESTIC_PASSWORD` set, the dated dir is also pushed
to that restic repo (S3/B2/SFTP/REST/local; password via `--password-file`, not env).
Every snapshot carries a stable `fileheron` tag plus a per-run `fileheron-<stamp>`
one, and retention selects on the stable tag - so the sweep only ever touches
fileHeron's own snapshots and a repo shared with another application is safe.

Without `BACKUP_RESTIC_REPO` every run says so (`this backup is local-only, on the
same disk as the data it protects`) and still exits 0. With it set, a run whose offsite
copy was NOT written - password missing, `restic` not installed, or the push failed -
exits **1** after the local backup and its retention are done, so the systemd unit's
`OnFailure=` alert fires instead of a nightly silent gap.

> **Upgrading to v2.12.0 with an existing restic repo:** snapshots written by
> earlier versions carry only the per-run tag, so retention will skip them and
> they will accumulate. Nothing was ever pruned before this release either, so
> this is not new - but to bring the backlog under the policy, adopt them once
> (needs `jq`):
>
> ```bash
> restic --repo "$BACKUP_RESTIC_REPO" snapshots --json \
>   | jq -r '.[] | select(any(.tags[]?; startswith("fileheron-"))) | .short_id' \
>   | xargs -r restic --repo "$BACKUP_RESTIC_REPO" tag --add fileheron
> ```
>
> The next nightly run then applies keep-daily 7 / weekly 4 / monthly 12 to
> them. Check what it would drop first with `forget --dry-run`.

Schedule it nightly. `install.sh` offers this at its end; at any later time:

```bash
sudo scripts/ops/install-units.sh
```

It installs a systemd timer (03:00) for this install - its directory, the user who owns
it and its compose project are filled into the unit templates in `scripts/ops/` - and
switches it on. Run it again after an upgrade that changes the templates: installed units
are copies. `scripts/ops/install-units.sh --to=/tmp/units` only writes the units there, to
read them first.

Or via host cron:

```cron
30 3 * * * cd /opt/fileHeron && ./scripts/backup.sh >> /var/log/fileheron-backup.log 2>&1
```

## Restore

```bash
./scripts/restore.sh ./backups/<stamp>/   # sha256-verifies, prompts for literal "restore", then reimports
```

`restore.sh` reads the manifest before it asks anything: a full backup (`db.sql`,
`redis.rdb` and the `files/` + `quarantine/` trees with their indexes - or, from before
v2.37.0, `files.tar.gz` + `quarantine.tar.gz`) replaces the database, Redis and
`data/files` + `data/quarantine`; a **pre-update backup** (`db.sql` + `redis.rdb`,
see below) replaces the database and Redis only and leaves the files alone. A
manifest of neither shape stops before anything is touched. A full backup's trees are
checked file by file against their indexes first; a missing, changed or extra file also
stops it before anything is touched. The database is dropped and re-imported only once
MariaDB's own healthcheck passes (up to 120 s); if it never does, `restore.sh` stops
there without dropping the database - check `docker compose logs db` and run it again.

### Restoring a pre-update backup

The in-app Update can back up the database and Redis first (a checkbox in the
Update dialog; always, by default, when the release upgrades the database). Those
backups land in `backups/pre-update/<stamp>_<from>-to-<to>/` - apart from the
nightly ones, so they are not counted by the nightly retention, not drilled and not
pushed to restic. The updater keeps the newest `updates.backup_keep` (3) and
deletes any older than `updates.backup_max_age_days` (30) on each update; the newest
one is always kept.

**Undo an update's data, the server itself is fine** (for example a migration that
went wrong): roll the app back, then restore:

```bash
scripts/rollback.sh <from-tag>          # or Rollback in /admin/system
./scripts/restore.sh backups/pre-update/<dir>
```

The database, Redis, ClamAV and tusd stay on their new versions; the old app runs
against them.

**The database (or Redis) did not come back during an update.** The job names the
backup and the old app is running again, but the data service is stuck on the
release's definition. Go back to the previous compose file first - enough whenever
the data directory itself is intact (a bad setting, an image problem):

```bash
git checkout <from-tag>                  # the compose file of the version you came from
docker compose up -d --no-deps db        # or redis
```

**MariaDB cannot read its datadir any more** (it upgraded `data/db` before failing),
or you need the old server version back: a major upgrade rewrites `data/db` in
place and cannot be undone, so go back to an empty datadir on the old version and
load the backup into it:

```bash
docker stop fileheron-backend fileheron-worker && docker compose stop db
docker run --rm -v "$PWD/data":/d alpine mv /d/db /d/db.failed-upgrade
git checkout <from-tag>                  # the compose file pins the old images
sed -i 's/^FH_TAG=.*/FH_TAG=<from-tag>/' .env
docker compose up -d db                  # fresh datadir, created from .env
./scripts/restore.sh backups/pre-update/<dir>
```

The next update upgrades again, after a fresh backup. A database-only restore
leaves files uploaded after the backup on disk without a row, and rows deleted
after it are back without their bytes; `restore_validate.py` lists both:

```bash
docker cp scripts/restore_validate.py fileheron-backend:/app/scripts/
docker compose exec -T backend python scripts/restore_validate.py
```

**Restore drills** prove the backup actually restores. `scripts/restore_drill_e2e.sh`
restores the latest backup into an **isolated throwaway compose project** (own name,
data, port - never touches the live stack), runs `alembic upgrade head`, then
`scripts/restore_validate.py` (row counts, on-disk files, no orphan FKs, schema at
head), and records success in `backups/LAST_SUCCESSFUL_DRILL`. It refuses an
auto-selected backup older than `DRILL_MAX_BACKUP_AGE_HOURS` (default 48), so a
drill cannot report green once backups have stopped arriving. It also fails a backup
whose dump declares fewer than 5 tables or that restores no user account, and checks
every live file in the configured storage (S3 included). The drill builds its throwaway
copy under `backups/` (`.drill-*`) - not in `/tmp`, which is RAM on many hosts - so it
needs free space there for the database plus every file; set `DRILL_WORKDIR` in the
unit (`Environment=`) to use another disk.

> **Neither the backup nor the drill runs until you schedule it.** The units in
> `scripts/ops/` ship with the repo; shipping is not scheduling. Install and
> enable them explicitly, and check the result — a copied-but-not-enabled unit
> is the failure mode that leaves an instance with no backups at all while the
> files look present:
>
> ```bash
> sudo scripts/ops/install-units.sh --drill   # the backup timer and the weekly drill
> systemctl list-timers 'fileheron-*'         # confirm both are listed and active
> ```
>
> (The unit names start with the install's compose project; `fileheron` is the default.)
> The units are copied, not symlinked, so run it again after changing a template or
> upgrading to a release that changes one. Both carry `OnFailure=<project>-alert-failure@%n.service`, which
> emails the app's admins; the script installs that unit with them. Set `BACKUP_RESTIC_REPO`/`BACKUP_RESTIC_PASSWORD` if you want the
> archive pushed offsite; unset means local-only.

## Upgrades

Prefer the **in-app self-update**: `/admin/system` polls GitHub (filtered to backend
`vX.Y.Z` tags, matched in full - so `v1.2.3-rc1` and the desktop client's
`client-v*` tags are skipped) and surfaces an "Update available" banner with the changelog;
**Update** drives the updater shim/executor and records the previous `FH_TAG` for
one-click rollback. Manual path:

```bash
git fetch --tags && git merge --ff-only vX.Y.Z      # the release tag, never main
sed -i 's/^FH_TAG=.*/FH_TAG=vX.Y.Z/' .env
./scripts/backup.sh
./scripts/deploy.sh                                  # verifies the image signatures, pulls by digest, rolls the app
docker compose up -d                                 # then the infra services the release changes
```

Never `git pull`: main carries database/Redis pin changes before they are released, and
`docker compose up -d` would apply them under the released app with no backup (MariaDB
upgrades itself in place). A plain `docker compose pull` checks no signature - use
`scripts/deploy.sh`.

**Release channel.** Each release is published for testing first and promoted once it
has run on testing instances for at least two days. **Stable** - the default - offers
only promoted releases; **Testing** also offers each release as soon as it is out, so
the instance helps prove it. Choose it under **Status & updates**, above the automatic
update settings; it applies to manual and automatic updates alike, and the page marks a
release that has not been promoted yet as a *Testing release*. Switching back to Stable
never goes back a version: the instance keeps the one it runs until a newer stable
release is out. `FH_TAG=latest` and a fresh `install.sh` mean the newest stable release;
`install.sh` then pins the release it installed (`FH_TAG=vX.Y.Z`). Re-running `install.sh`
fast-forwards the checkout to the release tag (it stops if the checkout has local commits
or has diverged); without `--tag` it keeps the version `.env` pins, and it never installs
one older than the running version.

**Automatic updates** are off by default. Turn them on under **Status & updates**; it
asks for your password, because they install releases without anyone entering it.
Choose which releases qualify (**patch only** - the default -, patch and minor, or any)
and how long a release must have been public first (default **24 h**, so a quick
follow-up fix can come out first). The task `auto_update` - its own row on Scheduled
tasks, daily at 03:30 site time - then schedules an eligible release exactly like
**Postpone**: new transfers pause, running ones finish (at most the drain wait), and the
update below runs with the usual pre-update backup. Admins are alerted when one is
scheduled and when it ends. A release whose automatic install fails or rolls back is not
retried automatically; newer releases, and a manual **Update**, still are. Releases
outside the chosen scope are announced as before.

Alembic migrations run from the backend entrypoint on every boot - idempotent
(`_has_table` / `_has_column` / `_has_index` guards), safe to re-run. **Roll-forward
only**; back up before upgrading. (Image downgrade after a forward migration needs an
`alembic stamp` from the newer image first.)

**What an in-app Update does**, in order - nothing on the host changes before the
backup has succeeded:

1. Works out which infra services (database, Redis, ClamAV, tusd) the release
   changes: a new image, a changed `docker-compose.yml` section, or a changed file
   the service mounts from the checkout (`docker/clamav/clamd.conf`).
2. Pulls the release's app images and the new infra images.
3. Backs up the database and Redis to `backups/pre-update/` when the Update
   dialog's box is checked - and regardless when the release changes the database
   (`updates.backup_on_db_change`). A failed backup stops the update with nothing
   changed.
4. Fast-forwards your checkout to the release commit (`git merge --ff-only`, as
   the checkout's owner), so `docker-compose.yml`, `docker/` and `scripts/` match
   the release.
5. Recreates the database and Redis if the release changes them, one at a time,
   each waiting for its healthcheck. The backend and worker are stopped
   meanwhile, so expect a few minutes of downtime when MariaDB upgrades itself
   (`MARIADB_AUTO_UPGRADE=1`). If the database or Redis does not come back
   healthy, the update stops, the old app is started again and the job names the
   backup to restore (see *Restoring a pre-update backup*).
6. Swaps backend, worker and frontend and waits for the new version; a failed
   start rolls the APP back automatically. Infra is never rolled back
   automatically - a MariaDB or Redis major has no way back in place.
7. Recreates ClamAV and tusd if the release changes them, with the new app
   already serving - neither is needed to answer a request, so the app is not
   kept down while ClamAV loads its signatures. A failure only adds a warning.
   Then it recreates the updater-shim.

**What the updater trusts.** Every server image published from v2.29.0 on is
signed when it is built (Sigstore cosign, keyless, under the identity of this
repository's release workflow on the release tag it was built for). The updater-shim verifies that
signature on the updater image for the requested version before running it, and
runs it by the verified digest; the executor verifies the backend, worker,
frontend and updater images the same way before swapping anything. An image
must be signed for the very tag it is pulled as: one without that signature - an
older signed image re-tagged as a newer release included - is refused and nothing
changes. The shim also refuses an
Update to a version older than the one running (it asks Docker, not the
request), and lets a Rollback return only to the version that was running before
the last update - it records that itself in `data/updater-private/`, a
root-owned directory the app containers never see (the first Rollback after
v2.29.0 has no record yet and is allowed with a warning). **If you publish your
own images** (a fork), set `GHCR_OWNER` in `.env` to your registry owner (the
app images in `docker-compose.yml`, the updater, and `scripts/deploy.sh` and
`scripts/rollback.sh`, which both read `.env` first, all follow it) and either `SHIM_REQUIRE_SIGNATURE=false` - you are
then trusting your registry account alone - or sign them the same way (the default
identity already follows `GHCR_OWNER`) and set
`SHIM_SIGNER_IDENTITY_RE` to your workflow's identity if you renamed the
repository. The signature must still be made on the image's own release tag: one
that your workflow did not make on `refs/tags/<that tag>` is refused even when your
expression matches it. The database, Redis, ClamAV and tusd images are pinned by digest in
`docker-compose.yml`, so a rebuild on Docker Hub arrives only with a release
that moves the pin, applied by the next update like any other infra change.

`install.sh` and `scripts/deploy.sh` apply the same policy before they pull: cosign runs
in a throwaway `alpine` container (so they need Docker Hub, the Alpine package mirror
and Sigstore reachable), every app image must be signed for the one release, and it is
then pulled by the verified digest. Either fails closed: a missing or wrong signature, or
a check that cannot run, stops it with nothing pulled or changed. Turn the check off with
`SHIM_REQUIRE_SIGNATURE=false` - in `.env`, or in the environment for a first
`install.sh` (set it in `.env` too, which the stack and the updater read).

**When the infra step is skipped** the app update still runs, and the job shows
a warning with the manual command:

```bash
git fetch --tags && git merge --ff-only <tag> \
  && docker compose up -d --no-deps db redis clamav tusd
```

It skips when the checkout has local edits to files the release changes, has
diverged, or is ahead of the release with infra changes the release does not
have; when a `docker-compose.override.yml` exists or `.env` sets `COMPOSE_FILE`
(the updater cannot apply either); when the install is not a git checkout or is a
shallow clone; when the release's compose file needs a variable your `.env` lacks;
or when `updates.infra_sync` is off. Keep site settings in `.env`, not in
`docker-compose.yml`. Your host Traefik config and the `scripts/ops/` systemd units
(copies) stay manual. If the host reboots while the data layer is being
recreated, bring the rest back with `docker compose up -d`.

**The first update from a version without this** (v2.18.0 and older) already runs
the new updater - the shim always runs the target release's executor - so it syncs
infra and backs up before a database upgrade; the checkbox itself appears in the
Update dialog from the following update on.

**Scripted deploy / rollback (bootstrap + hotpatch).** `scripts/deploy.sh` pulls
the GHCR images for `FH_TAG`, taken from the environment first and `.env` second
(so `FH_TAG=v1.2.3 scripts/deploy.sh` works), defaulting to `latest`. For a release
(`vX.Y.Z`, or `latest`, which is the release the backend image's version label names,
read from the registry) it first verifies every image's signature for that release as
above and exits **4** with nothing pulled if any is missing or was made for another
release, or **3** when the registry cannot be asked which release `latest` is; `dev-*` builds are never signed as a release and need
`SHIM_REQUIRE_SIGNATURE=false`. Releases before v2.29.0 carry no signature. `local-*`
tags build and are never checked.

If the pull fails it does **not** blindly build: with every image already present
locally (at its verified digest; at that tag with the check off) it proceeds with those
and builds nothing, and for a published
release tag (`vX.Y.Z`) it **fails with exit 3** rather than building - a local
build is not that release, and tagging it as one would overwrite the very image a
rollback needs. The build-from-source fallback remains for first install and for
hotpatch tags, which is what it exists for; local builds are not sticky, so the
next deploy tries GHCR again.

`scripts/rollback.sh` with no args lists the rollable tags; with a `<tag>` it pins
`FH_TAG=<tag>` in `.env` and rolls the four services onto it. (It used to re-tag
the target as `:latest` instead, which left `.env` still naming the broken version
so the next pull silently undid the rollback.) It requires the four service images
locally; the `updater-executor` image is not required, since the in-app updater
pulls that itself. `rollback.sh` pulls nothing: it runs images already on the host,
which a verified deploy, install or update put there.

Prefer the in-app updater for routine upgrades - it maintains its own rollback
state (`data/updater/rollback_target.json`) that a manual `FH_TAG` flip leaves
stale.

## Health checks & metrics

- `GET /api/health` → `{"status":"ok"}`, or `{"status":"db_unavailable"}` with a 503
  when the database is unreachable. A Redis or ClamAV outage does NOT change
  `status` - it adds a `degraded: [...]` field alongside `"status":"ok"`, because
  the app still serves requests with rate-limit and AV fail-open semantics.
  **Alert on the presence of `degraded`, not on `status`.** Build identifiers,
  pool stats and `degraded` are returned only to loopback / compose-network
  callers; a public caller gets bare liveness. The database is asked on a connection
  of its own, outside the app's pool, and the answer is remembered for two seconds - so
  a pool that is fully in use does not read as a database outage.
  Each container also has its own Docker healthcheck (`docker compose ps`).
- **Under load, requests queue at the door.** The app handles 25 API requests at a time
  (`DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW - 5`); the rest wait, holding nothing, and are
  served in turn. Measured on a small VM: 25, 100 and 200 visitors downloading a small
  file at once all got 26 to 29 downloads a second with no error - the wait per download
  grew from under a second to about 4 and 7 seconds - and a signed-in person was served
  throughout. Only a request that has waited `REQUEST_QUEUE_WAIT_SEC` (10 s) is answered
  `503 SERVER_BUSY` with `Retry-After: 2`. A warning line `at the limit` in the backend
  log is the sign that this happens; more capacity is a larger pool (`DB_POOL_SIZE` /
  `DB_POOL_MAX_OVERFLOW`, and MariaDB's `max_connections`) on a host that can carry it.
- **The background worker's healthcheck is its own heartbeat**: the worker writes the time
  to Redis every minute, and the check fails once that is five minutes old. An
  `unhealthy` `fileheron-worker` therefore means the worker is stopped or stuck - no mail
  is sent, uploads wait for their virus scan, nothing expires and no alarm is raised,
  because all of that runs in the worker. `docker inspect fileheron-worker --format
  '{{json .State.Health.Log}}'` holds the reason, and **Admin → Status & updates → Live
  checks** shows the same answer with the time of the last heartbeat. Docker does not
  restart an unhealthy container by itself: `docker compose restart worker`, then read
  `docker compose logs worker`. `/api/health` deliberately does not include the worker:
  it is the backend's own healthcheck and what an update waits on.
- `GET /api/metrics` - Prometheus exposition, guarded by `METRICS_BEARER_TOKEN` and/or `METRICS_ALLOWED_IPS` (cached `METRICS_CACHE_TTL_SEC`).

## Background jobs & housekeeping

The ARQ `worker` runs the cron set (no host crontab) plus event-driven AV scan + email
send. Cadences are admin-tunable on [Scheduled tasks](admin-guide.md#scheduled-tasks-adminscheduled-tasks);
every retention window is a setting (`0` disables that pruning job). Full list with
defaults: [ARQ workers + cron](developer-guide.md#arq-workers--cron).

## Common operational issues

- **clamd slow to come up** - first boot does a full `freshclam` sync (~150 MB); watch `docker compose logs clamav`.
- **tusd 500 on finalize** - usually a `TUS_HOOK_SECRET` mismatch between backend + tusd; restart both after changing.
- **Upload stalls at "finalising"** - `data/uploads` and `data/files` must resolve to the same mount inside the backend container.
- **Permission denied writing data/** - a missing bind-mount dir was recreated `root:root`. Chown only the app's own dirs:
  `docker run --rm -v "$PWD/data":/data alpine chown -R 1000:1000 /data/{uploads,quarantine,files,updater}` (no restart needed).
  Do **not** `chown -R 1000:1000 /data` wholesale - that also rewrites `data/db` and `data/valkey`, whose
  datadirs MariaDB and Valkey expect to own; they will refuse to start.

## Operator escape hatches

- **Lost admin access** - `docker compose exec backend python scripts/promote_user.py <email>`.
- **Lost password, and "Forgot password" cannot help** (no mail server set up yet, or the mail does not arrive) - `docker compose exec backend python scripts/set_password_link.py <email>` prints a set-password link for that account: valid for one hour and for one use, the same link an admin's "Force password reset" hands over. Open it in a browser, or pass it on as you would a password. Setting the password signs the account out everywhere. The run is in the audit log as `password_reset_requested` with `via: host-cli`. It clears no second factor and enables no disabled account.
- **Lost second factor** (authenticator and recovery codes both gone) - `docker compose exec backend python scripts/reset_2fa.py <email>` removes the user's TOTP and recovery codes and signs them out everywhere; add `--passkeys` to remove their passkeys too. The run is in the audit log as `two_factor_reset`. Where 2FA is required, they set it up again at their next sign-in. For an admin who also lost admin access, run `promote_user.py` as well.
- **Leave encryption at rest** (or roll back to a release from before it) - `docker compose exec backend python scripts/decrypt_files_at_rest.py --turn-off` decrypts every stored file; add `--purge-now` before such a rollback so no replaced copy is left behind. See [Encryption at rest](#encryption-at-rest).
- **Bypass ClamAV in CI/dev** - `AV_SKIP=true` (boot refuses `production + true`).
- **Rotate `JWT_SECRET`** - `docker compose exec backend python /app/scripts/rotate_jwt_secret.py` re-encrypts every
  Fernet-protected field (TOTP secrets, OIDC client secrets, public-link tokens,
  the encrypted SMTP/IMAP passwords, each secret's wrapped key and secret links)
  under the new secret - a secret's passphrase layer is untouched, so no passphrase
  is needed. Stop the worker, run
  with `OLD_JWT_SECRET`/`NEW_JWT_SECRET` set (`--dry-run` first; safe to re-run
  after a crash), update `.env`, restart backend + worker. Rotating *without* it
  locks out every TOTP user and breaks SSO, the stored SMTP password,
  public-link re-view and every active secret. The script ends every session in the same transaction (revokes every refresh token and stamps `sessions_invalidated_at`), so every user signs in again - plan a window. API tokens are NOT affected (unkeyed hashes); revoke them on the API-tokens page if they may have leaked too.
