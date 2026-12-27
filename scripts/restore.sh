#!/usr/bin/env bash
# fileHeron restore - reverses scripts/backup.sh.
#
# Usage:
#   scripts/restore.sh ./backups/2026-05-15_021500
#   scripts/restore.sh ./backups/pre-update/2026-09-26_120000_v2.18.0-to-v2.19.0
#
# What it does (with confirmations):
#   1. Verifies sha256s in manifest.txt, and decides from it what the backup
#      holds: a FULL backup (backup.sh: db.sql, redis.rdb, and the file trees -
#      files/ + quarantine/ with their .index files, or files.tar.gz +
#      quarantine.tar.gz from before the incremental layout) or a DATABASE
#      backup (the in-app updater's pre-update backup: db.sql, redis.rdb). A
#      full backup's trees are checked against their indexes. Anything else
#      stops here, before any change.
#   2. Stops the docker stack
#   3. Full backup only: wipes ./data/{files,quarantine} and copies the trees
#      (or extracts the tarballs) back under ./data/ - DESTRUCTIVE
#   4. Restores redis.rdb into the redis container's volume (removing the AOF
#      first - see the step itself for why that is load-bearing)
#   5. Restores DB via mariadb client (drops and re-imports DB_NAME)
#   6. Brings the stack back up
#
# This is irreversible. Read the prompts.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

if [ "${1:-}" = "" ]; then
    echo "Usage: $0 <backup-dir>" >&2
    exit 1
fi

BACKUP="$(cd "$1" && pwd)"

if [ ! -f "$BACKUP/manifest.txt" ]; then
    echo "FATAL: $BACKUP doesn't look like a fileHeron backup (no manifest.txt)" >&2
    exit 2
fi

# The install's settings; the caller's environment wins.
# shellcheck source=lib/install-env.sh
. "$SCRIPT_DIR/lib/install-env.sh"
fh_load_env "$ROOT/.env"
# shellcheck source=lib/backup-tree.sh
. "$SCRIPT_DIR/lib/backup-tree.sh"
: "${DB_NAME:=fileheron}"
: "${DB_ROOT_PASSWORD:?DB_ROOT_PASSWORD must be set in .env or environment}"

echo "[restore] verifying manifest …"
( cd "$BACKUP" && sha256sum -c manifest.txt )

# What the backup holds decides what gets touched, and it is decided HERE, before
# the prompt and before `down`. A pre-update backup has no tarballs: the old flow
# wiped data/files and only then failed on the missing files.tar.gz, destroying
# every upload on the way to an error. awk rather than a grep pipeline: with
# pipefail, `grep -q` closing the pipe early can SIGPIPE the writer and report a
# match as a failure.
listed() { awk -v f="$1" '$2 == f { found = 1 } END { exit !found }' "$BACKUP/manifest.txt"; }
listed_none() { for f in "$@"; do if listed "$f"; then return 1; fi; done; }
TREES="files.index quarantine.index"
TARBALLS="files.tar.gz quarantine.tar.gz"
# shellcheck disable=SC2086 # the two lists are word lists on purpose
if listed db.sql && listed redis.rdb && listed files.index && listed quarantine.index && listed_none $TARBALLS; then
    MODE=full LAYOUT=tree
elif listed db.sql && listed redis.rdb && listed files.tar.gz && listed quarantine.tar.gz && listed_none $TREES; then
    MODE=full LAYOUT=tarball
elif listed db.sql && listed redis.rdb && listed_none $TREES $TARBALLS; then
    MODE=db-redis LAYOUT=
else
    echo "FATAL: $BACKUP/manifest.txt lists neither a full backup (db.sql, redis.rdb," \
         "files.index + quarantine.index, or files.tar.gz + quarantine.tar.gz) nor a" \
         "database backup (db.sql, redis.rdb)" >&2
    exit 2
fi
# The manifest vouches for the indexes; the indexes vouch for every file.
if [ "$LAYOUT" = tree ]; then
    echo "[restore] checking files/ and quarantine/ against their indexes …"
    if ! tree_verify "$BACKUP" files || ! tree_verify "$BACKUP" quarantine; then
        echo "FATAL: the file trees in $BACKUP do not match their indexes - nothing was changed" >&2
        exit 2
    fi
fi
if [ -f "$BACKUP/KIND" ]; then
    echo "[restore] backup: $(tr '\n' ' ' < "$BACKUP/KIND")"
fi

# Which stack this is about to stop and wipe: said before the prompt, and
# refused when the project .env names is another install's.
fh_require_own_stack restore "$ROOT" || exit 2

echo
if [ "$MODE" = full ]; then
    echo "  WARNING: this will DELETE the current database, data/files, data/quarantine,"
    echo "           and Redis state, then restore from $BACKUP. This cannot be undone."
else
    echo "  WARNING: this will DELETE the current database and Redis state, then restore"
    echo "           them from $BACKUP. data/files and data/quarantine are NOT touched."
    echo "           This cannot be undone."
fi
echo
read -r -p "  Type 'restore' to proceed: " ANSWER
[ "$ANSWER" = "restore" ] || { echo "[restore] aborted"; exit 3; }

echo "[restore] stopping stack …"
docker compose down

if [ "$MODE" = full ]; then
    echo "[restore] wiping local data …"
    # Through a container, like the ownership fix below. The files belong to
    # uid 1000 (the containers'), and a plain `rm -rf` as whoever ran this
    # script failed for any account that is neither that uid nor root - after
    # `down`, so the stack was stopped and nothing was restored. The two empty
    # directories are handed to the caller, who copies into them next.
    docker run --rm -v "$ROOT/data":/d alpine:3.25.1 sh -c \
        'rm -rf /d/files /d/quarantine && mkdir -p /d/files /d/quarantine && chown "$0" /d/files /d/quarantine' \
        "$(id -u):$(id -g)"

    if [ "$LAYOUT" = tree ]; then
        # A copy, never hard links: the restored tree is the app's to change,
        # and a link would let it change the backup too. --reflink=auto makes
        # it cheap where the filesystem shares blocks.
        echo "[restore] copying the file trees …"
        cp -a --reflink=auto "$BACKUP/files/." data/files/
        cp -a --reflink=auto "$BACKUP/quarantine/." data/quarantine/
    else
        echo "[restore] restoring file archives …"
        tar -C data -xzf "$BACKUP/files.tar.gz"
        tar -C data -xzf "$BACKUP/quarantine.tar.gz"
    fi

    # The containers run as UID 1000; the dirs above were just recreated as whoever
    # invoked this script. On any host where that is not uid 1000, the backend,
    # worker and tusd cannot write after the restore and uploads fail immediately -
    # at the worst possible moment. install.sh and restore_drill_e2e.sh both already
    # do this; restore.sh was the outlier (audit 2026-07-30).
    echo "[restore] fixing ownership for the containers (UID 1000) …"
    docker run --rm -v "$ROOT/data":/d alpine:3.25.1 chown -R 1000:1000 /d/files /d/quarantine
else
    echo "[restore] database backup: data/files and data/quarantine are left as they are"
fi

echo "[restore] restoring redis snapshot …"
# Redis runs with `--appendonly yes`, and a Redis 7 server started with AOF
# enabled IGNORES dump.rdb completely - if there is no AOF it creates an empty
# one ("Creating AOF base file ... on server start") rather than loading the
# RDB. Copying the snapshot into /data was therefore a no-op that reported
# success: the restored instance came back EMPTY, losing every rate-limit
# bucket and every queued ARQ job, and nothing said so (audit 2026-07-30,
# ops-4). Verified against redis:7-alpine and 8.10, both with and without the AOF
# directory present; Valkey, which the service runs now, forked from Redis 7.2
# and loads the same way.
#
# The sequence that works, and the reason for each step:
#   1. stop redis and remove BOTH the AOF directory and the live dump.rdb
#   2. copy the backup's RDB in
#   3. start redis with AOF OFF, so it actually loads the RDB
#   4. CONFIG SET appendonly yes - rebuilds the AOF from the loaded dataset
#   5. recreate the service normally; it now reads that AOF
docker compose up -d redis
sleep 2
REDIS_CID="$(docker compose ps -q redis)"
# The loader below runs the service's own image - the one this container was
# created from, digest pin and overrides included - not a tag written here that
# a pin bump in docker-compose.yml would leave behind.
REDIS_IMAGE="$(docker inspect --format '{{.Image}}' "$REDIS_CID")"
: "${REDIS_IMAGE:?could not read the image of the redis service container}"
docker compose stop redis
docker run --rm -v "$ROOT/data/valkey":/d alpine:3.25.1 sh -c 'rm -rf /d/appendonlydir /d/dump.rdb'
docker cp "$BACKUP/redis.rdb" "$REDIS_CID:/data/dump.rdb"
docker run --rm -v "$ROOT/data/valkey":/d alpine:3.25.1 chown 999:1000 /d/dump.rdb

# The loader below holds ./data/valkey. v2.13.1 hardened this whole sequence in
# scripts/restore_drill_e2e.sh and the fixes were never brought back here - to
# the REAL restore path - so all three defects it found lived on in this file:
# a `sleep` standing in for a readiness gate, a discarded CONFIG SET error
# reply, and an AOF check that could not observe the rewrite it named. Ported
# below. The severity difference is deliberate and stays: the drill FAILS where
# this WARNS, because a human is watching a restore and an empty redis costs
# rate-limit buckets and queued jobs, not data - whereas the drill's whole job
# is to go red on its own.
REDIS_LOADER=fileheron-redis-restore
loader_down() {
    docker exec "$REDIS_LOADER" redis-cli SHUTDOWN NOSAVE >/dev/null 2>&1 || true
    docker rm -f -v "$REDIS_LOADER" >/dev/null 2>&1 || true
}
# `set -euo pipefail` is on, and every step between here and the shutdown can
# fail. Without this trap that left a RUNNING container holding the redis data
# directory, mid-restore, with `docker compose up -d redis` never reached.
trap loader_down EXIT

echo "[restore] loading redis snapshot with AOF disabled …"
docker rm -f -v "$REDIS_LOADER" >/dev/null 2>&1 || true
# The service's image (REDIS_IMAGE). `rdb-version-check relaxed`: a backup taken before the
# move to Valkey holds a Redis 8 RDB, whose version Valkey otherwise refuses;
# relaxed loads it unless it holds a type Valkey lacks (then the WARNING below).
docker run -d --rm --name "$REDIS_LOADER" \
    -v "$ROOT/data/valkey":/data "$REDIS_IMAGE" \
    valkey-server --appendonly no --rdb-version-check relaxed > /dev/null

# Wait for DBSIZE to return an INTEGER, not for the socket to answer. redis-cli
# exits 0 even on an error reply, so a PING loop breaks as soon as the port is
# open - while redis is still loading - and DBSIZE then returns "LOADING Redis
# is loading the dataset in memory", which this script would report as an empty
# snapshot. `sleep 3` was the same bet with worse odds: fine on a small RDB,
# wrong on a production-sized one, i.e. wrong exactly when a restore matters.
REDIS_KEYS=""
for _ in $(seq 1 60); do
    out="$(docker exec "$REDIS_LOADER" redis-cli DBSIZE 2>/dev/null | tr -d '\r' || true)"
    case "$out" in
        ''|*[!0-9]*) sleep 1; continue ;;
    esac
    REDIS_KEYS="$out"; break
done

# "never answered" and "answered zero" are different diagnoses; reporting them
# identically is how a control teaches people to ignore it.
if [ -z "$REDIS_KEYS" ]; then
    echo "[restore] WARNING: redis never finished loading ${BACKUP}/redis.rdb within 60s" >&2
else
    echo "[restore] redis loaded ${REDIS_KEYS} keys from the snapshot"
    if [ "$REDIS_KEYS" -eq 0 ]; then
        # A loading server drops keys whose TTL has passed, and an instance can
        # hold nothing but TTL'd keys (ARQ results, health-check): an older
        # snapshot of such an instance loads as 0 and is fine. Same reading as
        # restore_drill_e2e.sh, which fails where this warns.
        rdb_check="$(docker exec "$REDIS_LOADER" valkey-check-rdb /data/dump.rdb 2>&1 | tr -d '\r' || true)"
        rdb_keys="$(sed -n 's/^\[info\] \([0-9][0-9]*\) keys read$/\1/p' <<<"$rdb_check")"
        rdb_expired="$(sed -n 's/^\[info\] \([0-9][0-9]*\) already expired$/\1/p' <<<"$rdb_check")"
        case "$rdb_keys$rdb_expired" in
            ''|*[!0-9]*)
                echo "[restore] WARNING: the redis snapshot loaded 0 keys and valkey-check-rdb could not read ${BACKUP}/redis.rdb" >&2 ;;
            *)
                if [ "$rdb_keys" -eq 0 ]; then
                    echo "[restore] WARNING: the redis snapshot ${BACKUP}/redis.rdb holds 0 keys" >&2
                elif [ "$rdb_keys" -gt "$rdb_expired" ]; then
                    echo "[restore] WARNING: redis loaded 0 keys although ${BACKUP}/redis.rdb holds $((rdb_keys - rdb_expired)) unexpired - the snapshot was not loaded" >&2
                else
                    echo "[restore] all ${rdb_keys} keys in the snapshot have expired since the backup - nothing left to load"
                fi ;;
        esac
    fi
fi

# Rebuild the AOF from what was just loaded, so the normal (AOF-on) service
# start below reads the restored dataset instead of an empty log.
#
# Read the reply: redis-cli exits 0 on an error reply and writes it to stdout,
# so `> /dev/null` made "ERR Unable to turn on AOF" indistinguishable from OK.
cfg="$(docker exec "$REDIS_LOADER" redis-cli CONFIG SET appendonly yes 2>&1 | tr -d '\r' || true)"
if [ "$cfg" != "OK" ]; then
    echo "[restore] WARNING: redis refused CONFIG SET appendonly yes: ${cfg:-<no reply>}" >&2
fi

# Wait for the rewrite to FINISH before shutting the loader down. This was
# `sleep 2`, which can cut a running rewrite in half and leave a partial AOF -
# the very failure the next check would then blame on the restart. And that
# check read aof_last_bgrewrite_status, which is initialised to `ok` and only
# moves to `err` once a rewrite has actually failed: it reported `ok` whether or
# not any rewrite had ever run, so it could not detect the condition it named.
# aof_enabled + aof_rewrite_in_progress are the fields that can.
aof_ready=0
for _ in $(seq 1 60); do
    info="$(docker exec "$REDIS_LOADER" redis-cli INFO persistence 2>/dev/null | tr -d '\r' || true)"
    if grep -q '^aof_enabled:1$' <<<"$info" \
       && grep -q '^aof_rewrite_in_progress:0$' <<<"$info"; then
        grep -q '^aof_last_bgrewrite_status:ok$' <<<"$info" \
            || echo "[restore] WARNING: redis AOF rewrite reported an error" >&2
        aof_ready=1; break
    fi
    sleep 1
done
[ "$aof_ready" = "1" ] \
    || echo "[restore] WARNING: redis AOF rewrite did not finish within 60s" >&2

loader_down
trap - EXIT
docker compose up -d redis

echo "[restore] restoring database …"
docker compose up -d db
# Pass the password via MYSQL_PWD (forwarded by `docker compose exec -e
# MYSQL_PWD`) instead of `-p"$pwd"` so the secret never lands in the host's
# `ps aux`.
export MYSQL_PWD="$DB_ROOT_PASSWORD"
# Readiness is mariadb's OWN healthcheck, the drill's gate, never a bare
# SELECT 1. On a fresh datadir (the documented "MariaDB cannot read its datadir"
# recovery) the entrypoint first runs a TEMPORARY init server that answers and
# is then shut down, so a loop that broke on the first SELECT could break
# against it and DROP into the restart gap. And the old loop ran DROP and the
# import whether or not the server ever answered.
db_ready=0
for _ in $(seq 1 60); do
    if docker compose exec -T -e MYSQL_PWD db healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1; then
        db_ready=1; break
    fi
    sleep 2
done
if [ "$db_ready" != "1" ]; then
    echo "[restore] FATAL: the database did not become ready within 120s - nothing was dropped or imported." >&2
    echo "[restore] Check 'docker compose logs db', then run this restore again." >&2
    exit 1
fi
docker compose exec -T -e MYSQL_PWD db mariadb -uroot \
    -e "DROP DATABASE IF EXISTS \`$DB_NAME\`; CREATE DATABASE \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
docker compose exec -T -e MYSQL_PWD db mariadb -uroot "$DB_NAME" < "$BACKUP/db.sql"
unset MYSQL_PWD

echo "[restore] starting full stack …"
docker compose up -d

# The restore used to end on "done - verify by signing in", and signing in works
# on a host whose .env holds another JWT_SECRET than the backup was made under:
# the database and the files are back, and every two-factor secret, the stored
# mail password, every public link and every file encrypted at rest is
# unreadable. .env is never part of a backup. restore_validate.py decrypts a
# sample of each and says so; the weekly drill has always run it, the restore
# an operator runs in an emergency had not.
BACKEND="${COMPOSE_PROJECT_NAME:-fileheron}-backend"
echo "[restore] waiting for the backend (it migrates the restored database) …"
backend_ready=0
for _ in $(seq 1 60); do
    if [ "$(docker inspect -f '{{.State.Health.Status}}' "$BACKEND" 2>/dev/null || true)" = "healthy" ]; then
        backend_ready=1; break
    fi
    sleep 3
done
if [ "$backend_ready" != "1" ]; then
    echo "[restore] WARNING: the data is restored, but the backend did not become healthy within" >&2
    echo "[restore] 3 minutes, so the restore could not be checked. See 'docker compose logs backend'." >&2
    exit 1
fi
echo "[restore] checking what was restored …"
# The validator lives in the repository's scripts/, not in the image.
docker cp "$ROOT/scripts/restore_validate.py" "$BACKEND:/app/scripts/restore_validate.py"
VALIDATION="$(mktemp)"
if docker compose exec -T backend python scripts/restore_validate.py 2>&1 | tee "$VALIDATION"; then
    rm -f "$VALIDATION"
    echo "[restore] done - the restored data checks out. Sign in to confirm."
else
    echo "[restore] The data is restored, but it does NOT check out: see the FAIL lines above." >&2
    # Explained only when it is what failed: the first real run printed this
    # under a restore whose one failed check was "no users".
    if grep -q 'JWT_SECRET does not match' "$VALIDATION"; then
        {
            echo "[restore] \"JWT_SECRET does not match\" means the .env of this install is not the one the"
            echo "[restore] backup was made under (.env is never part of a backup). Put the original"
            echo "[restore] JWT_SECRET into $ROOT/.env and run 'docker compose up -d'. Until then two-factor"
            echo "[restore] secrets, the stored mail password, public links, secrets and files encrypted at"
            echo "[restore] rest cannot be read. Nothing is lost while the backup and that .env exist."
        } >&2
    fi
    rm -f "$VALIDATION"
    exit 1
fi
