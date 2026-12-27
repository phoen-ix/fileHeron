#!/usr/bin/env bash
# fileHeron backup - produces a dated archive under ./backups/<stamp>/.
#
# Contents:
#   db.sql                - mysqldump of the MariaDB database (in full, every night)
#   redis.rdb             - Valkey snapshot (rate-limit counters, ARQ queue; in full)
#   files/                - ./data/files (finalized uploads) and ./data/quarantine
#   quarantine/             (AV positives), INCREMENTAL: rsync --link-dest against
#                           the previous backup, so a file unchanged since then is
#                           a hard link to the same bytes and costs no space
#   files.index           - sha256 of every file in files/ and quarantine/
#   quarantine.index        (format and checks: scripts/lib/backup-tree.sh)
#   manifest.txt          - sha256 of db.sql, redis.rdb and the two indexes
#
# Seven nights of the tree therefore cost one copy of the store plus what
# changed. They were seven gzipped tarballs of all of it: single-threaded gzip
# over incompressible ciphertext, ~35 min for 100 GB, past the unit's timeout
# (audit 2026-12, I1-19). Needs rsync on the host. Backups taken before this are
# still restored and drilled (files.tar.gz + quarantine.tar.gz).
#
# If $BACKUP_RESTIC_REPO is set (e.g. "s3:s3.amazonaws.com/my-bucket/repo",
# "rest:https://restic.example.com/", or a local path), the produced archive
# is also pushed to a restic repo using $BACKUP_RESTIC_PASSWORD.
#
# Safe to interrupt: artifacts are staged in ./backups/.partial-<stamp>/ and the
# directory is renamed to ./backups/<stamp>/ only after manifest.txt is written.
# An interrupted run therefore leaves no directory that looks complete, and the
# retention sweep only ever counts (and deletes) directories that have a
# manifest. The header previously claimed staging happened under /tmp; it did
# not - artifacts were written straight into the final directory.
#
# Encryption at rest: with it on, files/ and quarantine/ hold
# ciphertext whose keys are wrapped under JWT_SECRET - which lives in .env, and
# .env is deliberately NOT in this backup. Keep a copy of .env somewhere safe
# and apart from these archives: a restore without it brings the database back
# and not one encrypted file (scripts/restore_validate.py says so).
#
# Recovery: see scripts/restore.sh.

set -euo pipefail
# Owner-only, like the updater's backups/pre-update: db.sql holds every password
# hash and Fernet ciphertext, and under the default umask it landed 0644 in a
# 0755 directory - readable by any local account on the host.
umask 077

# Resolve paths relative to repo root.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

# The install's settings (the caller's environment wins) and its own stack.
# shellcheck source=lib/install-env.sh
. "$SCRIPT_DIR/lib/install-env.sh"
fh_load_env "$ROOT/.env"
fh_require_own_stack backup "$ROOT" || exit 1

: "${DB_NAME:=fileheron}"
: "${DB_ROOT_PASSWORD:?DB_ROOT_PASSWORD must be set in .env or environment}"

STAMP="$(date -u +%Y-%m-%d_%H%M%S)"
FINAL="$ROOT/backups/$STAMP"
# Stage into a sibling `.partial` directory and rename only once the manifest is
# written. Artifacts used to be written straight into the final directory, so an
# interrupted run (the shipped systemd unit has a TimeoutStartSec, and SIGTERM
# is silent) left a half-written directory that looks exactly like a good backup
# to the retention sweep below (audit 2026-07-30). The rename is atomic within
# the same filesystem.
DEST="$ROOT/backups/.partial-$STAMP"
rm -rf "$DEST"
mkdir -p "$DEST"
# Never leave a partial behind, however we exit.
trap 'rm -rf "$DEST"' EXIT

echo "[backup] $STAMP - starting"

if ! command -v rsync >/dev/null 2>&1; then
    echo "[backup] FATAL: rsync is not installed on the host; it copies data/files" \
         "incrementally (e.g. apt install rsync)" >&2
    exit 1
fi
# shellcheck source=lib/backup-tree.sh
. "$SCRIPT_DIR/lib/backup-tree.sh"

# NOT CAPTURED HERE, AND REQUIRED FOR A USABLE RESTORE: .env, specifically
# JWT_SECRET. Every Fernet field in the DB (TOTP secrets, OIDC client secrets,
# SMTP/IMAP passwords, public-link tokens, webhook secrets) is encrypted under a
# key derived from it. Restore this backup onto a host with a different
# JWT_SECRET and all of those rows come back intact and permanently unreadable,
# while every superficial check passes. Secrets are deliberately kept OUT of
# ./backups (it is a plain directory, often synced onward) - so back .env up
# separately, in your password manager or secret store. scripts/restore_validate.py
# samples those fields and fails loudly if the key does not match.
#
# CONSISTENCY WINDOW: the DB dump below is point-in-time, but the file tree is
# copied afterwards, so the two are not a matched pair. A file deleted between
# the two steps (the hourly expiry cron is the usual cause) leaves a DB row
# pointing at bytes that are not in the copy. That specific direction is what
# restore_validate.py's "all live files exist in storage" check reports after a
# restore, and the weekly drill runs it - so the failure is detected rather than
# silently shipped. Closing the window properly needs the app quiesced for the
# duration; not worth it at this scale (audit 2026-07-30).

# 1. MariaDB dump.
# Pass the password via the MYSQL_PWD env var rather than `-p"$pwd"` on
# the command line. `MYSQL_PWD=… docker compose exec -e MYSQL_PWD …` keeps
# the secret out of the host's `ps aux` (env vars set with the
# `VAR=value cmd` form aren't in /proc/<pid>/cmdline; -e without a value
# forwards from the caller env into the container). Mirrors the
# --password-file pattern used for restic below.
echo "[backup] dumping MariaDB ($DB_NAME) …"
MYSQL_PWD="$DB_ROOT_PASSWORD" docker compose exec -T -e MYSQL_PWD db \
    mariadb-dump -uroot \
    --single-transaction --quick --lock-tables=false \
    "$DB_NAME" > "$DEST/db.sql"

# 2. Files + quarantine, against the newest COMPLETE backup that holds trees
# (a manifest and a files.index). Chosen by name like the retention sweep
# below; a tarball-era backup has no tree to link against, so the first night
# after the change copies everything once.
PREV=""
for d in "$ROOT"/backups/20*/; do
    d="${d%/}"
    if [ -f "$d/manifest.txt" ] && [ -f "$d/files.index" ]; then PREV="$d"; fi
done

# rsync exits 24 - not 0 - when a file vanished between its listing and its
# copy ("some files vanished before they could be transferred"). That is the
# hourly expiry cron or the orphan reclaim deleting during the run: the copy
# is complete for everything that still exists, so it is a warning, as tar's
# exit 1 was. It used to abort the run under `set -e`, and the EXIT trap took
# the already-complete db.sql with it. Anything else non-zero is a real error.
copy_tree() {
    local tree="$1" rc=0 link=()
    if [ -n "$PREV" ] && [ -d "$PREV/$tree" ]; then
        link=(--link-dest="$PREV/$tree")
        echo "[backup] copying data/$tree (unchanged files linked to $(basename "$PREV")) …"
    else
        echo "[backup] copying data/$tree (in full: no earlier backup holds it as a tree) …"
    fi
    # --modify-window=-1: a file counts as unchanged (and is linked, not copied)
    # only when its size AND its mtime to the nanosecond match. rsync's default
    # compares whole seconds, so a same-size rewrite within the second of the
    # previous copy was linked to the old bytes - measured. Needs rsync 3.1.3+
    # (2018); an older one stops the backup with its own error.
    set +e
    rsync -a --modify-window=-1 ${link[@]+"${link[@]}"} "$ROOT/data/$tree/" "$DEST/$tree/"
    rc=$?
    set -e

    if [ "$rc" -eq 24 ]; then
        echo "[backup] WARNING: files under data/$tree vanished while it was being copied;" \
             "the copy is complete but is not a point-in-time image"
        echo "$tree: rsync exit 24 - files were removed during the copy" >> "$DEST/warnings.txt"
    elif [ "$rc" -ne 0 ]; then
        echo "[backup] FATAL: rsync failed on data/$tree (exit $rc)" >&2
        exit "$rc"
    fi
    echo "[backup] indexing $tree/ …"
    if ! tree_index "$DEST" "$tree" "$PREV"; then
        echo "[backup] FATAL: could not index $tree/" >&2
        exit 1
    fi
}

copy_tree files
copy_tree quarantine

# 3. Valkey snapshot - issue SAVE, read its reply, then copy dump.rdb out.
#
# redis-cli exits 0 on an error reply, so `SAVE > /dev/null` shipped whatever
# dump.rdb was already there - hours or days old - under tonight's manifest
# whenever Valkey refused (LOADING after a restart, a disk error). The executor's
# pre-update backup has always read the reply. "Background save already in
# progress" is an automatic BGSAVE writing that very file: wait it out.
echo "[backup] saving Redis …"
save_reply=""
for _ in $(seq 1 60); do
    save_reply="$(docker compose exec -T redis redis-cli SAVE 2>&1 | tr -d '\r')" || true
    case "$save_reply" in
        *[Bb]ackground\ save\ already\ in\ progress*) sleep 5 ;;
        *) break ;;
    esac
done
if [ "$save_reply" != "OK" ]; then
    echo "[backup] FATAL: redis SAVE answered '${save_reply:-<nothing>}' - its dump.rdb may be stale, so none is taken" >&2
    exit 1
fi
REDIS_CID="$(docker compose ps -q redis)"
docker cp "$REDIS_CID:/data/dump.rdb" "$DEST/redis.rdb"

# 4. Manifest with sha256s.
echo "[backup] hashing artifacts …"
(
    cd "$DEST"
    sha256sum db.sql redis.rdb files.index quarantine.index > manifest.txt
)

# 4b. Promote the staged directory. Everything above succeeded and manifest.txt
# exists, so this is now a complete backup; the rename is what makes it visible
# to the retention sweep and to the restore drill.
mv "$DEST" "$FINAL"
trap - EXIT
DEST="$FINAL"

# 5. Local retention - keep last 7 dated dirs. Restic remote (if
# configured) holds older snapshots via its own keep-* policy below. Runs
# BEFORE the push, so an offsite outage cannot stop it (see step 6).
echo "[backup] pruning local backups (keep last 7) …"
# Only COMPLETE backups (those with a manifest.txt) count toward the keep-7
# window, and only they are eligible for deletion. Pruning purely by directory
# mtime meant seven aborted runs in a row evicted the last good backup - the
# retention policy actively destroying the thing it exists to preserve.
#
# Ordering is by NAME, not mtime: STAMP is `%Y-%m-%d_%H%M%S`, so a reverse
# lexical sort is exactly chronological, and unlike mtime it cannot be
# rewritten by a sync tool, a restore, or a `touch`. This also drops the
# `ls`-parsing that shellcheck flagged (SC2045) once it was finally run.
#
# `if` rather than a trailing `&&`: under `set -e` + `pipefail` the loop adopts
# the exit status of its last command, so a final iteration whose test is false
# fails the whole pipeline and aborts the script - after the backup is already
# written, one line short of reporting success. A manifest-less directory that
# sorts last (`pre-v2.7.2-…`, since `p` > `2`) did exactly that.
#
# One path per LINE, read by bash - never `| xargs rm -rf`. xargs splits on
# blanks, so under an install path with a space in it (`install.sh --dir=`
# takes any) every line became two arguments: for
# `/srv/my apps/fileHeron/backups/<stamp>/` it ran `rm -rf` on `/srv/my` and on
# `apps/fileHeron/backups/<stamp>/`. A sibling directory named like the part
# before the space was removed every night, and no old backup ever was
# (found 2026-12-13; shellcheck does not see it).
for d in "$ROOT"/backups/*/; do
    if [ -f "$d/manifest.txt" ]; then printf '%s\n' "$d"; fi
done | sort -r | tail -n +8 | while IFS= read -r old; do
    rm -rf -- "$old"
done

# Sweep abandoned stages from earlier interrupted runs.
find "$ROOT/backups" -maxdepth 1 -type d -name '.partial-*' -mmin +180 -exec rm -rf {} + 2>/dev/null || true


# 6. Optional restic push - the OFFSITE copy.
#
# Its outcome is recorded rather than left to `set -e`, for two reasons. A
# configured repo whose push was SKIPPED (password missing, restic not
# installed) printed a line on stderr and exited 0, so OnFailure= never fired
# and the operator went on believing an offsite copy existed. And a push that
# FAILED aborted the script before local retention, so every night of a restic
# outage left one more full copy of data/ on the data disk. Retention now runs
# first (step 5), and a configured offsite that did not complete fails the run
# at the very end - after the local backup is safely in place.
OFFSITE_OK=0
if [ -z "${BACKUP_RESTIC_REPO:-}" ]; then
    echo "[backup] NOTICE: BACKUP_RESTIC_REPO is not set - this backup is local-only," \
         "on the same disk as the data it protects."
    OFFSITE_OK=1
elif [ -z "${BACKUP_RESTIC_PASSWORD:-}" ]; then
    echo "[backup] ERROR: BACKUP_RESTIC_REPO is set but BACKUP_RESTIC_PASSWORD is missing - no offsite copy" >&2
elif ! command -v restic >/dev/null 2>&1; then
    echo "[backup] ERROR: BACKUP_RESTIC_REPO is set but restic is not installed on the host - no offsite copy" >&2
else
    echo "[backup] pushing to restic repo $BACKUP_RESTIC_REPO …"
    # Stash the password in a 0600 temp file and pass it via
    # restic's --password-file. Avoids `export RESTIC_PASSWORD`
    # which would leave the secret in /proc/<pid>/environ for
    # the duration of the restic call (readable by any process
    # running as the same user).
    PWD_FILE="$(mktemp)"
    chmod 600 "$PWD_FILE"
    # `trap` cleanup so we don't leak the file on error/exit.
    trap 'rm -f "$PWD_FILE"' EXIT
    printf '%s' "$BACKUP_RESTIC_PASSWORD" > "$PWD_FILE"
    # TWO tags, and the stable one is load-bearing. `fileheron-$STAMP` is
    # unique per run, so it can only ever identify a snapshot - it cannot
    # select the set. Retention in step 7 needs a tag that is the same on
    # every snapshot we own, both to find ours and to leave anyone else's
    # alone; see the comment there.
    if { restic --repo "$BACKUP_RESTIC_REPO" --password-file "$PWD_FILE" \
            snapshots > /dev/null 2>&1 \
         || restic --repo "$BACKUP_RESTIC_REPO" --password-file "$PWD_FILE" init; } \
       && restic --repo "$BACKUP_RESTIC_REPO" --password-file "$PWD_FILE" \
            backup --tag fileheron --tag "fileheron-$STAMP" "$DEST"; then
        OFFSITE_OK=1
    else
        echo "[backup] ERROR: the restic push failed - no offsite copy of $DEST" >&2
    fi
    rm -f "$PWD_FILE"
    trap - EXIT
fi

# 7. Restic forget + prune - drops snapshots beyond the retention
# window so the remote repo doesn't grow without bound. Mirrors the
# password-via-file pattern from step 6; reuses the same temp file
# when restic is enabled.
if [ -n "${BACKUP_RESTIC_REPO:-}" ] && [ "$OFFSITE_OK" = 1 ]; then
    PWD_FILE="$(mktemp)"
    chmod 600 "$PWD_FILE"
    trap 'rm -f "$PWD_FILE"' EXIT
    printf '%s' "$BACKUP_RESTIC_PASSWORD" > "$PWD_FILE"
    echo "[backup] applying restic retention …"
    # `--tag fileheron --group-by ''` is what makes this command mean what the
    # comment above says, and without BOTH it means close to the opposite.
    #
    # restic's default grouping is `host,paths`, and step 4b writes each night
    # into a NEW dated directory - so every snapshot had its own distinct path,
    # landed in a group of one, and `--keep-daily 7` dutifully kept the one
    # snapshot in it. Thirty nightly snapshots went in and thirty came out:
    # retention had never once dropped anything, and the repo grew without
    # bound exactly as this block exists to prevent. `--group-by ''` puts them
    # all in a single group, which is the only grouping under which a
    # date-based policy can mean anything for per-run paths.
    #
    # The tag filter is the other half. `forget` with no filter considers EVERY
    # snapshot in the repo, so on a repo shared with another application ours
    # was the only one being spared: a co-tenant taking hourly snapshots lost
    # 10 of 12 to fileHeron's keep-daily policy on each nightly run. Measured,
    # both halves, against restic in a throwaway repo.
    #
    # Snapshots written before this fix carry only `fileheron-<stamp>` and so
    # are not selected here. That is deliberate and not a regression - nothing
    # was ever forgotten before either - but it does mean the old backlog stays
    # until adopted; README documents the one-off `restic tag --add fileheron`.
    restic --repo "$BACKUP_RESTIC_REPO" --password-file "$PWD_FILE" \
        forget --tag fileheron --group-by '' \
        --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --prune \
        > /dev/null
    rm -f "$PWD_FILE"
    trap - EXIT
fi

echo "[backup] done - $DEST"
echo "[backup] sizes:"
du -sh "$DEST"/* | sed 's/^/[backup]   /'
# Said on every run, because it is learnt too late otherwise: after a restore
# onto a host with another JWT_SECRET everything looks fine and nothing
# encrypted can be read.
echo "[backup] NOT in this backup, and needed to read it back: $ROOT/.env (JWT_SECRET)."
echo "[backup] Keep a copy apart from the backups; Admin -> Settings -> Backup exports it under a passphrase."

# For the admin's status page: when the last backup finished and whether an
# offsite copy was written. data/updater is the one directory the backend reads
# that this script can write; best effort, a backup is not failed over it.
LAST_BACKUP="$ROOT/data/updater/last_backup.json"
if [ -z "${BACKUP_RESTIC_REPO:-}" ]; then offsite=null; elif [ "$OFFSITE_OK" = 1 ]; then offsite=true; else offsite=false; fi
# chmod, not a wider mask: the backend's uid has to read it, and nothing else
# this script writes may be readable by anyone but its owner. data/updater
# belongs to uid 1000; an account with another uid writes through a container,
# as restore.sh does for the data directories.
RECORD="$(printf '{"finished_at":"%s","name":"%s","offsite":%s}' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$STAMP" "$offsite")"
if { printf '%s\n' "$RECORD" > "$LAST_BACKUP.tmp" \
     && chmod 644 "$LAST_BACKUP.tmp" \
     && mv "$LAST_BACKUP.tmp" "$LAST_BACKUP"; } 2>/dev/null; then
    :
elif printf '%s\n' "$RECORD" | docker run --rm -i -v "$ROOT/data/updater":/d alpine:3.25.1 sh -c \
        'cat > /d/last_backup.json.tmp && chmod 644 /d/last_backup.json.tmp && mv /d/last_backup.json.tmp /d/last_backup.json' \
        >/dev/null 2>&1; then
    :
else
    rm -f "$LAST_BACKUP.tmp" 2>/dev/null || true
    echo "[backup] NOTE: could not record this run in $LAST_BACKUP (the status page will not show it)."
fi
if [ "$OFFSITE_OK" != 1 ]; then
    # Exit non-zero so systemd marks the unit failed and OnFailure= alerts. The
    # local backup above is complete; the offsite copy is what is missing.
    echo "[backup] FAILED: BACKUP_RESTIC_REPO is configured but no offsite copy was written" >&2
    exit 1
fi
