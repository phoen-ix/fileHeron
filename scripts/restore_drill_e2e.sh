#!/usr/bin/env bash
# fileHeron end-to-end restore drill.
#
# Proves a backup actually restores - the gap the README flags ("the restore
# path has not been exercised end-to-end"). Unlike scripts/restore.sh (which
# overwrites the LIVE stack), this restores into a fully ISOLATED throwaway
# compose project and never touches production data:
#   - distinct COMPOSE_PROJECT_NAME (fileheron_drill) -> distinct containers
#   - distinct COMPOSE_HOST_ROOT (a temp workspace) -> distinct data dirs
#   - APP_BACKEND_PORT remapped off :8000 so it can't collide with the live API
#   - seeding disabled (empty ADMIN_BOOTSTRAP_*/TEST_ACCOUNT_*) so restored data
#     stays pristine for validation
# It then runs scripts/restore_validate.py inside the throwaway backend, records
# the success timestamp, and tears the throwaway project + workspace down.
#
# Steps: artifact check -> restore db/files/quarantine/redis into the throwaway
# stack -> `alembic upgrade head` (the image's entrypoint; exercises forward
# migration of an old backup) -> restore_validate.py.
#
# Safe to run from cron/systemd: alerts on non-zero exit, always tears down (even
# on failure), and only ever operates on the `fileheron_drill` project.
#
# Usage:
#   scripts/restore_drill_e2e.sh [<backup-dir>]   # defaults to the newest backup
#   FH_TAG=vX.Y.Z scripts/restore_drill_e2e.sh    # drill a release's images
#                                                 # before updating to it

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"
# shellcheck source=lib/backup-tree.sh
. "$SCRIPT_DIR/lib/backup-tree.sh"

PROJECT="fileheron_drill"
WORKSPACE=""

log() { echo "[drill] $*"; }
fail() { echo "[drill] FAIL: $*" >&2; exit 1; }

# --- pick the backup --------------------------------------------------------
if [ -n "${1:-}" ]; then
    BACKUP="$(cd "$1" && pwd)"
else
    BACKUP="$(find "$ROOT/backups" -maxdepth 1 -mindepth 1 -type d -name '20*' | sort | tail -1)"
    [ -n "$BACKUP" ] || fail "no backup found under ./backups"
fi
[ -f "$BACKUP/manifest.txt" ] || fail "$BACKUP is not a fileHeron backup (no manifest.txt)"

# --- refuse stale evidence --------------------------------------------------
#
# The selection above takes the newest backup BY NAME and asserted nothing
# about its age. So once backups stopped arriving - which is exactly what the
# tar self-destruct in backup.sh used to cause, silently - this drill happily
# re-verified the same old archive and refreshed LAST_SUCCESSFUL_DRILL every
# week. A green drill then meant "some old backup is still intact", not
# "backups are being taken", while docs/operator-guide.md and docs/engineering/deploy-and-backups.md both cite that file
# as proof the pipeline works. A drill that cannot go red when the pipeline
# stops is not evidence.
: "${DRILL_MAX_BACKUP_AGE_HOURS:=48}"
backup_age_hours() {
    local dir="$1" stamp epoch="" now
    stamp="$(basename "$dir")"
    # Directory names are `date -u +%Y-%m-%d_%H%M%S` - the same field the
    # selection sorts on, so trusting it here is consistent with trusting it
    # there. Fall back to mtime for a hand-passed directory that does not
    # follow the convention.
    if [[ "$stamp" =~ ^([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9]{2})([0-9]{2})([0-9]{2})$ ]]; then
        epoch="$(date -u -d \
            "${BASH_REMATCH[1]} ${BASH_REMATCH[2]}:${BASH_REMATCH[3]}:${BASH_REMATCH[4]}" \
            +%s 2>/dev/null || echo "")"
    fi
    [ -n "$epoch" ] || epoch="$(stat -c %Y "$dir")"
    now="$(date -u +%s)"
    echo $(( (now - epoch) / 3600 ))
}

AGE_HOURS="$(backup_age_hours "$BACKUP")"
if [ "$AGE_HOURS" -gt "$DRILL_MAX_BACKUP_AGE_HOURS" ]; then
    if [ -n "${1:-}" ]; then
        log "WARNING: $BACKUP is ${AGE_HOURS}h old (limit ${DRILL_MAX_BACKUP_AGE_HOURS}h);" \
            "drilling it anyway because it was named explicitly"
    else
        fail "newest backup is ${AGE_HOURS}h old (limit ${DRILL_MAX_BACKUP_AGE_HOURS}h)" \
             "- backups have stopped arriving. Fix the backup job first; a drill" \
             "against a stale archive proves nothing about the pipeline."
    fi
fi

log "drilling backup: $BACKUP (${AGE_HOURS}h old)"

# --- 0. cheap artifact integrity check first --------------------------------
#
# These checks used to live in scripts/restore_drill.sh, which the v1.56.0
# "remove dead code and stale scaffolding" pass deleted while this script still
# called it. Under `set -e` with `|| fail`, THIS DRILL THEN ABORTED AT STEP 0 -
# every run, from v1.56.0 (2026-07-03) until the 2026-07-30 audit found it. The
# weekly restore drill was reported as proven and scheduled while it had not
# executed once. Inlined here so there is no separate file to mistake for dead
# code again.
log "verifying artifacts ..."
artifact_fail=0
artifact_check() {
    local name="$1"; shift
    if "$@" >/dev/null 2>&1; then
        log "  PASS: $name"
    else
        echo "[drill]   FAIL: $name" >&2
        artifact_fail=$((artifact_fail + 1))
    fi
}

artifact_check "manifest sha256s match" \
    bash -c "cd '$BACKUP' && sha256sum -c manifest.txt"
# The file trees (scripts/lib/backup-tree.sh), or a backup from before them.
if [ -f "$BACKUP/files.index" ]; then
    LAYOUT=tree
    artifact_check "files/ matches files.index" tree_verify "$BACKUP" files
    artifact_check "quarantine/ matches quarantine.index" tree_verify "$BACKUP" quarantine
else
    LAYOUT=tarball
    artifact_check "files.tar.gz lists cleanly" tar -tzf "$BACKUP/files.tar.gz"
    artifact_check "quarantine.tar.gz lists cleanly" tar -tzf "$BACKUP/quarantine.tar.gz"
fi
artifact_check "db.sql has a SQL header" \
    bash -c "head -n 5 '$BACKUP/db.sql' | grep -qE '(MariaDB|MySQL|sqlite|^-- )'"
artifact_check "redis.rdb has the REDIS or VALKEY magic header" \
    bash -c "head -c 9 '$BACKUP/redis.rdb' | grep -qE '^(REDIS|VALKEY)'"

# A dump that parses but declares almost nothing is the dangerous case: it
# passes every header check and restores an empty instance.
# `grep -c` with no match prints 0 AND exits 1, so the old `|| echo 0` made the
# value "0\n0", the `-lt` test errored, and the `if` took the PASS branch: a dump
# with no table at all passed the check written for one with too few.
create_count="$(grep -c '^CREATE TABLE' "$BACKUP/db.sql" 2>/dev/null)" || true
case "$create_count" in ''|*[!0-9]*) create_count=0 ;; esac
log "  info: db.sql declares $create_count tables"
if [ "$create_count" -lt 5 ]; then
    echo "[drill]   FAIL: db.sql declares only $create_count tables (expected dozens)" >&2
    artifact_fail=$((artifact_fail + 1))
else
    log "  PASS: db.sql table count is plausible"
fi

[ "$artifact_fail" -eq 0 ] || fail "$artifact_fail artifact check(s) failed"

# --- load secrets/config from .env (reused; the stack is isolated) ----------
#
# A caller-supplied FH_TAG MUST win over .env: `FH_TAG=vX.Y.Z` is how a release
# is drilled BEFORE the host runs it, so its migrations meet real data first.
# `set -a` + `.` assigns unconditionally, so the drill restored into whatever
# .env pinned and reported PASS for a version it never started (2026-09-25:
# asked for v2.18.0, validated v2.17.2's schema head). deploy.sh had the same
# defect and carries the same fix. Unset = .env's tag, i.e. the version this
# host runs, which is what the weekly timer should keep drilling.
FH_TAG_FROM_CALLER="${FH_TAG-}"
FH_TAG_CALLER_SET="${FH_TAG+set}"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
if [ -n "${FH_TAG_CALLER_SET:-}" ]; then FH_TAG="$FH_TAG_FROM_CALLER"; fi
: "${DB_NAME:=fileheron}"
: "${DB_ROOT_PASSWORD:?DB_ROOT_PASSWORD must be set (.env or env)}"
: "${FH_TAG:=latest}"
export FH_TAG
log "drilling images FH_TAG=$FH_TAG"

# --- isolated environment for every compose call ----------------------------
# The workspace receives a fresh MariaDB datadir and a full copy of the file
# trees, so it belongs on disk. It was `mktemp` under ${TMPDIR:-/tmp}, which the
# unit does not set, and /tmp on the reference host is a 7.8 GB RAM-backed
# tmpfs: once data/files and the database passed a few GB the drill failed with
# ENOSPC and held that much host RAM while it ran. Default: beside the backups,
# on the disk they already fill. DRILL_WORKDIR moves it.
DRILL_WORKDIR="${DRILL_WORKDIR:-$ROOT/backups}"
mkdir -p "$DRILL_WORKDIR"
WORKSPACE="$(mktemp -d "$DRILL_WORKDIR/.drill-XXXXXX")"
export COMPOSE_PROJECT_NAME="$PROJECT"
export COMPOSE_HOST_ROOT="$WORKSPACE"
export APP_BACKEND_PORT=18000          # off the live :8000
export AV_SKIP=true
export ENVIRONMENT=development          # AV_SKIP is refused under production
# Disable bootstrap + dev seeding so the restored data is what we validate.
export ADMIN_BOOTSTRAP_EMAIL="" ADMIN_BOOTSTRAP_PASSWORD=""
export TEST_ACCOUNT_EMAIL="" TEST_ACCOUNT_PASSWORD="" TEST_ACCOUNT_DISPLAY_NAME=""

dc() { docker compose -f "$ROOT/docker-compose.yml" "$@"; }

cleanup() {
    log "tearing down throwaway project ..."
    # Not part of the compose project, so `dc down` does not see it - and it
    # bind-mounts the workspace, so a leftover blocks the rm below.
    docker rm -f "${PROJECT}-redis-restore" >/dev/null 2>&1 || true
    dc down -v --remove-orphans >/dev/null 2>&1 || true
    [ -n "$WORKSPACE" ] && rm -rf "$WORKSPACE" 2>/dev/null || true
    # data dirs may be written root-owned by the containers; force-remove.
    [ -n "$WORKSPACE" ] && [ -d "$WORKSPACE" ] && \
        docker run --rm -v "$(dirname "$WORKSPACE")":/w alpine:3.25.0 rm -rf "/w/$(basename "$WORKSPACE")" >/dev/null 2>&1 || true
}
trap cleanup EXIT

# --- prepare the throwaway workspace ----------------------------------------
log "preparing isolated workspace at $WORKSPACE ..."
mkdir -p "$WORKSPACE/data/db" "$WORKSPACE/data/valkey" "$WORKSPACE/data/files" \
         "$WORKSPACE/data/quarantine" "$WORKSPACE/data/uploads" "$WORKSPACE/data/updater" \
         "$WORKSPACE/docker/mariadb"
# init.sh, not init.sql: the .sql was renamed away on 2026-07-30 (6629aa7) and
# this line kept copying it, so `set -e` killed the drill on the next Sunday
# tick and every one after. The unit failed silently and
# backups/LAST_SUCCESSFUL_DRILL kept showing an old timestamp - the same
# "the drill has been broken for months" finding as last time (audit #2).
cp "$ROOT/docker/mariadb/init.sh" "$WORKSPACE/docker/mariadb/init.sh"
# The UID-1000 containers must own the bind-mount dirs (see the data-dir gotcha).
docker run --rm -v "$WORKSPACE/data":/d alpine:3.25.0 chown -R 1000:1000 /d >/dev/null

if [ "$LAYOUT" = tree ]; then
    # A copy, never hard links into the backup: the throwaway stack owns it.
    log "copying the file trees ..."
    cp -a --reflink=auto "$BACKUP/files/." "$WORKSPACE/data/files/"
    cp -a --reflink=auto "$BACKUP/quarantine/." "$WORKSPACE/data/quarantine/"
else
    log "extracting file archives ..."
    tar -C "$WORKSPACE/data" -xzf "$BACKUP/files.tar.gz"
    tar -C "$WORKSPACE/data" -xzf "$BACKUP/quarantine.tar.gz"
fi
docker run --rm -v "$WORKSPACE/data":/d alpine:3.25.0 chown -R 1000:1000 /d/files /d/quarantine >/dev/null

# --- bring up db + redis, restore into them ---------------------------------
log "starting throwaway db + redis ..."
dc up -d db redis
export MYSQL_PWD="$DB_ROOT_PASSWORD"
# Readiness is mariadb's OWN healthcheck, never a bare SELECT. The workspace is
# a FRESH datadir every run, so mariadb's entrypoint first runs a TEMPORARY
# initialisation server that accepts connections and is then shut down before
# the real one starts. The old gate broke out of its retry loop on the first
# successful SELECT - which can be that temp server - and then re-tested once,
# UNRETRIED, after it had gone: the 2026-09-13 drill failed two seconds in with
# "throwaway db never came up" while the identical script passed on 2026-09-06,
# because the race is timing-dependent. Same failure family as the redis
# PING-loop defect (a probe that passes against a server that is not the one you
# are about to use), and deliberately the same readiness shape as
# scripts/run_mariadb_tests.sh - keep the two in step.
db_ready=0
for _ in $(seq 1 60); do
    if dc exec -T -e MYSQL_PWD db healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then
        db_ready=1; break
    fi
    sleep 2
done
[ "$db_ready" = "1" ] || fail "throwaway db never came up"

log "restoring database ..."
dc exec -T -e MYSQL_PWD db mariadb -uroot \
    -e "DROP DATABASE IF EXISTS \`$DB_NAME\`; CREATE DATABASE \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
dc exec -T -e MYSQL_PWD db mariadb -uroot "$DB_NAME" < "$BACKUP/db.sql"
unset MYSQL_PWD

log "restoring redis snapshot ..."
# This was `docker cp` + restart, against a server running `--appendonly yes`.
# Redis 7 with AOF enabled IGNORES dump.rdb - with no AOF present it creates an
# empty one instead of loading the RDB - so the restored instance came back
# empty and the drill asserted nothing about it. A quarter of what this drill
# claims to prove would have passed identically with a snapshot of zeros past
# its header.
#
# scripts/restore.sh:74-117 already carries the diagnosis and the sequence that
# works; this is that sequence, scoped to the throwaway project. The loader
# container is named per-project so it cannot collide with a real restore
# running at the same time.
REDIS_CID="$(dc ps -q redis)"
# The loader runs the service's own image, as in restore.sh.
REDIS_IMAGE="$(docker inspect --format '{{.Image}}' "$REDIS_CID")"
[ -n "$REDIS_IMAGE" ] || fail "could not read the image of the redis service container"
REDIS_LOADER="${PROJECT}-redis-restore"
dc stop redis >/dev/null
docker run --rm -v "$WORKSPACE/data/valkey":/d alpine:3.25.0 \
    sh -c 'rm -rf /d/appendonlydir /d/dump.rdb' >/dev/null
docker cp "$BACKUP/redis.rdb" "$REDIS_CID:/data/dump.rdb"
docker run --rm -v "$WORKSPACE/data/valkey":/d alpine:3.25.0 chown 999:1000 /d/dump.rdb >/dev/null

docker rm -f "$REDIS_LOADER" >/dev/null 2>&1 || true
# relaxed: a backup from before the move to Valkey holds a Redis 8 RDB (restore.sh).
docker run -d --rm --name "$REDIS_LOADER" \
    -v "$WORKSPACE/data/valkey":/data "$REDIS_IMAGE" \
    valkey-server --appendonly no --rdb-version-check relaxed >/dev/null
# Wait for DBSIZE to return an INTEGER, not for the socket to answer.
#
# A PING loop is not a readiness gate here. redis-cli exits 0 even when the
# server replies with an error, so `redis-cli PING >/dev/null && break` breaks
# on the first iteration as soon as the port is open - while redis is still
# loading the dataset. DBSIZE then returns "LOADING Redis is loading the
# dataset in memory", which is not a number, and the check below would call
# that a corrupt backup. On this instance's 28 KB snapshot that never happens;
# on a production-sized RDB it is the normal case, so the control would fail
# loudly and blame the backup for its own impatience. Polling DBSIZE for a
# pure integer waits for exactly the condition we care about and yields the
# value in the same step.
REDIS_KEYS=""
for _ in $(seq 1 60); do
    out="$(docker exec "$REDIS_LOADER" redis-cli DBSIZE 2>/dev/null | tr -d '\r' || true)"
    case "$out" in
        ''|*[!0-9]*) sleep 1; continue ;;
    esac
    REDIS_KEYS="$out"; break
done

loader_down() {
    docker exec "$REDIS_LOADER" redis-cli SHUTDOWN NOSAVE >/dev/null 2>&1 || true
    docker rm -f "$REDIS_LOADER" >/dev/null 2>&1 || true
}

# Distinct from "loaded 0 keys" on purpose: one means the snapshot is empty,
# the other means we never got a usable answer. Reporting them the same way is
# how a control teaches people to ignore it.
if [ -z "$REDIS_KEYS" ]; then
    loader_down
    fail "redis never finished loading $BACKUP/redis.rdb within 60s (DBSIZE never returned a number)"
fi

# What the snapshot HOLDS, read from the file itself - DBSIZE alone cannot say.
#
# A server that loads an RDB drops every key whose TTL has already passed. The
# drill runs ~1.5 h after the nightly backup, and since the move to Valkey
# (v2.35.0) started the dataset afresh, every key in it carries a TTL: ARQ
# results (1 h), the health-check key, in-progress markers. So on 2026-12-06 a
# sound 41 KB snapshot of 161 keys loaded as 0, and the `DBSIZE == 0` hard fail
# below called it "empty or not loaded" - a false alarm that would have repeated
# every Sunday. valkey-check-rdb reports keys read and keys already expired;
# it runs AFTER the load, so its expired count is never below what the load
# dropped. It reads a pre-Valkey Redis RDB too (it only notes that loading
# needs `rdb-version-check relaxed`).
rdb_check="$(docker exec "$REDIS_LOADER" valkey-check-rdb /data/dump.rdb 2>&1 | tr -d '\r')" \
    || { loader_down; fail "valkey-check-rdb rejected $BACKUP/redis.rdb: $(tail -n 3 <<<"$rdb_check")"; }
RDB_KEYS="$(sed -n 's/^\[info\] \([0-9][0-9]*\) keys read$/\1/p' <<<"$rdb_check")"
RDB_EXPIRED="$(sed -n 's/^\[info\] \([0-9][0-9]*\) already expired$/\1/p' <<<"$rdb_check")"
case "$RDB_KEYS$RDB_EXPIRED" in
    ''|*[!0-9]*) loader_down
                 fail "valkey-check-rdb printed no key counts for $BACKUP/redis.rdb: $(tail -n 3 <<<"$rdb_check")" ;;
esac
log "redis loaded ${REDIS_KEYS} of ${RDB_KEYS} keys in the snapshot (${RDB_EXPIRED} expired since the backup)"

# Hard failures, not the warnings restore.sh emits. There, a human is watching
# and an empty redis costs rate-limit buckets and queued jobs, not data. Here
# the whole point is to be the control that goes red on its own - and a drill
# that only warns is a drill that passes. "Empty" and "not loaded" stay two
# diagnoses; "every key had expired" is neither, and passes.
if [ "$RDB_KEYS" -eq 0 ]; then
    loader_down
    fail "the redis snapshot $BACKUP/redis.rdb holds 0 keys - the backup captured an empty redis"
fi
if [ "$REDIS_KEYS" -eq 0 ] && [ "$RDB_KEYS" -gt "$RDB_EXPIRED" ]; then
    loader_down
    fail "redis restored 0 keys although $BACKUP/redis.rdb holds $((RDB_KEYS - RDB_EXPIRED)) unexpired - the snapshot was not loaded"
fi
if [ "$REDIS_KEYS" -eq 0 ]; then
    log "  info: all ${RDB_KEYS} keys in the snapshot carried a TTL that has passed - nothing left to load"
fi

# Rebuild the AOF from what was just loaded, so the AOF-on service start below
# reads the restored dataset instead of an empty log.
#
# Check the reply. redis-cli exits 0 on an error reply and writes it to stdout,
# so redirecting to /dev/null made "ERR Unable to turn on AOF" indistinguishable
# from OK.
cfg="$(docker exec "$REDIS_LOADER" redis-cli CONFIG SET appendonly yes 2>&1 | tr -d '\r' || true)"
if [ "$cfg" != "OK" ]; then
    loader_down
    fail "redis refused CONFIG SET appendonly yes: ${cfg:-<no reply>}"
fi

# Wait for the rewrite to FINISH before shutting the loader down.
#
# This was `sleep 2` followed by SHUTDOWN NOSAVE, which can cut a rewrite that
# is still running and leave a partial AOF - the exact failure the next check
# would then blame on the restart. The old assertion looked at
# aof_last_bgrewrite_status, which is initialised to `ok` and only moves to
# `err` when a rewrite has actually failed, so it read `ok` whether or not a
# rewrite had ever run: it could not detect the condition its own message
# named. aof_enabled + aof_rewrite_in_progress are the fields that can.
aof_ready=0
for _ in $(seq 1 60); do
    info="$(docker exec "$REDIS_LOADER" redis-cli INFO persistence 2>/dev/null | tr -d '\r' || true)"
    if grep -q '^aof_enabled:1$' <<<"$info" \
       && grep -q '^aof_rewrite_in_progress:0$' <<<"$info"; then
        grep -q '^aof_last_bgrewrite_status:ok$' <<<"$info" \
            || { loader_down; fail "redis AOF rewrite reported an error after CONFIG SET appendonly yes"; }
        aof_ready=1; break
    fi
    sleep 1
done
[ "$aof_ready" = "1" ] || { loader_down; fail "redis AOF rewrite did not finish within 60s"; }

loader_down
dc up -d redis

# Prove it survived the AOF-on restart, which is the step the old code got
# wrong: loading into a throwaway server proves nothing if the real one then
# comes up empty.
REDIS_KEYS_AFTER=""
for _ in $(seq 1 60); do
    out="$(dc exec -T redis redis-cli DBSIZE 2>/dev/null | tr -d '\r' || true)"
    case "$out" in
        ''|*[!0-9]*) sleep 1; continue ;;
    esac
    REDIS_KEYS_AFTER="$out"; break
done
if [ -z "$REDIS_KEYS_AFTER" ]; then
    fail "redis never became readable after the AOF-on restart (DBSIZE never returned a number)"
fi
log "redis serving ${REDIS_KEYS_AFTER} keys after the AOF-on restart"
# Only meaningful when the loader held something: a snapshot whose keys had
# all expired (see above) loads as 0 and restarts as 0, correctly.
if [ "$REDIS_KEYS" -gt 0 ] && [ "$REDIS_KEYS_AFTER" -eq 0 ]; then
    fail "redis came back empty after restart - the AOF did not adopt the restored dataset"
fi

# --- bring up backend: entrypoint runs `alembic upgrade head` on the restored
#     schema (exercises forward-migration of an old backup), then serves ------
log "starting throwaway backend (migrates restored schema) ..."
dc up -d backend
for _ in $(seq 1 60); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' "${PROJECT}-backend" 2>/dev/null)" = "healthy" ] && break
    sleep 3
done
[ "$(docker inspect -f '{{.State.Health.Status}}' "${PROJECT}-backend" 2>/dev/null)" = "healthy" ] \
    || fail "throwaway backend never became healthy (migration or boot failure)"

# --- validate ---------------------------------------------------------------
log "running restore_validate.py inside the throwaway backend ..."
# The repo-root scripts/ isn't baked into the backend image (only backend/scripts
# is). Copy the validator in at /app/scripts so its backend-root + alembic.ini
# detection resolves to /app.
docker cp "$ROOT/scripts/restore_validate.py" "${PROJECT}-backend:/app/scripts/restore_validate.py"
if dc exec -T backend python scripts/restore_validate.py; then
    STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "$STAMP  $BACKUP" > "$ROOT/backups/LAST_SUCCESSFUL_DRILL"
    log "PASS - recorded $STAMP in backups/LAST_SUCCESSFUL_DRILL"
    exit 0
else
    fail "restore_validate reported failures"
fi
