#!/usr/bin/env bash
# The first day of an install, done for real - what 7,000 tests never tried:
#
#   1. install.sh installs the newest published release (image signatures on)
#      into a scratch directory, as its own compose project on its own ports;
#   2. the first admin is created with the setup token, signs in and stores a
#      mail password (an encrypted setting);
#   3. scripts/backup.sh backs the install up;
#   4. a change is made, scripts/restore.sh brings the backup back: the change
#      is gone and the restore's own check passes;
#   5. the same restore under ANOTHER JWT_SECRET must fail and say why.
#
# The installer and the scripts are THIS checkout's (copied over the release's
# after the install), the stack is the published release: the pair a newcomer
# gets on the day a release goes out. Every finding about a newcomer's first day
# lay outside the suites - an installer that could install no release, a restore
# that reported success under the wrong secret (2026-12).
#
#   scripts/first_day_check.sh [--keep]
#
# FH_TAG (default latest), PORT_BASE (default 24400; the API is PORT_BASE+3),
# FIRST_DAY_DIR (default: a new directory under /var/tmp). --keep leaves the
# stack up and the directory in place. Needs docker, git, openssl, curl, rsync.
# Run it as root or as uid 1000 (the uid the containers write as): the release's
# data directories belong to that uid.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEEP=0
[ "${1:-}" = "--keep" ] && KEEP=1
PORT="${PORT_BASE:-24400}"
API=$((PORT + 3))
WORK="${FIRST_DAY_DIR:-$(mktemp -d /var/tmp/fh-firstday.XXXXXX)}"
# The directory's name is the compose project install.sh derives - and it ends
# in _e2e, the mark of a throwaway stack in this repository.
PROJECT="fileheron_firstday_e2e"
INSTALL="$WORK/$PROJECT"
BASE="http://127.0.0.1:$API"

log() { printf '[first-day] %s\n' "$*"; }
fail() { printf '[first-day] FAIL: %s\n' "$*" >&2; exit 1; }

if [ -n "$(docker ps -aq --filter "name=^${PROJECT}-")" ]; then
    fail "containers named ${PROJECT}-* exist already (an earlier run with --keep?); remove them first"
fi

teardown() {
    local rc=$?
    if [ "$KEEP" = 1 ]; then
        log "kept: $INSTALL (docker compose -p $PROJECT down -v removes the stack)"
        exit "$rc"
    fi
    if [ -f "$INSTALL/docker-compose.yml" ]; then
        if [ "$rc" != 0 ]; then
            (cd "$INSTALL" && docker compose -p "$PROJECT" logs --tail=60 backend 2>&1 | sed 's/^/[first-day] | /') || true
        fi
        (cd "$INSTALL" && docker compose -p "$PROJECT" down -v >/dev/null 2>&1) || true
        docker run --rm -v "$INSTALL":/r alpine:3.25.1 sh -c 'rm -rf /r/data /r/backups' >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK"
    exit "$rc"
}
trap teardown EXIT

in_install() { (cd "$INSTALL" && env -u COMPOSE_PROJECT_NAME "$@"); }
setting() { { grep -E "^$1=" "$INSTALL/.env" || true; } | tail -n 1 | cut -d= -f2-; }
api() { # METHOD PATH [JSON]; prints the body, fails on an HTTP error
    local method="$1" path="$2" body="${3:-}"
    curl -sS --fail-with-body -X "$method" "$BASE$path" \
        ${TOKEN:+-H "Authorization: Bearer $TOKEN"} \
        ${body:+-H 'Content-Type: application/json' -d "$body"}
}
json_field() { sed -n "s/.*\"$1\":\"\\([^\"]*\\)\".*/\\1/p"; }

# --- 1. install ---------------------------------------------------------------
log "installing ${FH_TAG:-latest} into $INSTALL (ports $PORT / $API)"
env -u COMPOSE_PROJECT_NAME APP_FRONTEND_PORT="$PORT" APP_BACKEND_PORT="$API" \
    bash "$ROOT/install.sh" --url="http://localhost:$PORT" --dir="$INSTALL" --backup=no \
    ${FH_TAG:+--tag="$FH_TAG"} > "$WORK/install.log" 2>&1 \
    || { tail -n 30 "$WORK/install.log" >&2; fail "install.sh did not finish"; }
grep -q 'every image is signed for it by the release workflow' "$WORK/install.log" \
    || fail "the install did not verify the image signatures"
[ "$(setting COMPOSE_PROJECT_NAME)" = "$PROJECT" ] || fail ".env names the project '$(setting COMPOSE_PROJECT_NAME)', not $PROJECT"
[ "$(setting UPDATER_HOST_WORKSPACE)" = "$INSTALL" ] || fail ".env does not hand the updater this install's directory"
RELEASE="$(setting FH_TAG)"
log "installed $RELEASE"

log "waiting for the backend"
for _ in $(seq 1 90); do
    if curl -fsS "$BASE/api/health" >/dev/null 2>&1; then break; fi
    sleep 2
done
curl -fsS "$BASE/api/health" >/dev/null || fail "the backend never answered on $BASE"

# The scripts about to be released, on the release that is out.
cp -R "$ROOT/scripts/." "$INSTALL/scripts/"

# --- 2. the first admin --------------------------------------------------------
TOKEN=""
PASSWORD="First-Day-$(openssl rand -hex 8)"
api POST /api/setup/admin "{\"email\":\"admin@first-day.example\",\"password\":\"$PASSWORD\",\"display_name\":\"First Day\",\"setup_token\":\"$(setting SETUP_TOKEN)\"}" >/dev/null \
    || fail "the setup wizard's request was refused"
TOKEN="$(api POST /api/auth/login "{\"email\":\"admin@first-day.example\",\"password\":\"$PASSWORD\"}" | json_field access_token)"
[ -n "$TOKEN" ] || fail "the new admin could not sign in"
api PUT /api/admin/settings/email '{"host":"smtp.first-day.example","port":587,"user":"files","password":"a-mail-password","from_email":"files@first-day.example","from_name":"before the backup","tls_mode":"starttls"}' >/dev/null \
    || fail "the mail settings could not be saved"
log "first admin created, signed in, mail password stored"

# --- 3. backup ------------------------------------------------------------------
in_install bash scripts/backup.sh > "$WORK/backup.log" 2>&1 || { tail -n 20 "$WORK/backup.log" >&2; fail "backup.sh failed"; }
grep -q "compose project '$PROJECT'" "$WORK/backup.log" || fail "the backup did not say which project it acted on"
grep -q 'NOT in this backup' "$WORK/backup.log" || fail "the backup did not say that .env is not in it"
[ -f "$INSTALL/data/updater/last_backup.json" ] || fail "the backup left no record for the status page"
BACKUP="$(find "$INSTALL/backups" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | tail -n 1)"
[ -f "$BACKUP/manifest.txt" ] || fail "no backup directory with a manifest"
log "backed up to $(basename "$BACKUP")"

# --- 4. change, restore, compare ------------------------------------------------
api PUT /api/admin/settings/email '{"from_name":"after the backup"}' >/dev/null || fail "could not change a setting after the backup"
[ "$(api GET /api/admin/settings/email | json_field from_name)" = "after the backup" ] || fail "the change after the backup did not take"
log "restoring"
if ! echo restore | in_install bash scripts/restore.sh "$BACKUP" > "$WORK/restore.log" 2>&1; then
    tail -n 40 "$WORK/restore.log" >&2
    fail "restore.sh failed on its own backup"
fi
grep -q 'the restored data checks out' "$WORK/restore.log" || fail "the restore did not report its check"
TOKEN="$(api POST /api/auth/login "{\"email\":\"admin@first-day.example\",\"password\":\"$PASSWORD\"}" | json_field access_token)"
[ -n "$TOKEN" ] || fail "the admin could not sign in after the restore"
[ "$(api GET /api/admin/settings/email | json_field from_name)" = "before the backup" ] \
    || fail "the change made after the backup survived the restore"
log "restored: the later change is gone, the restore's check passed"

# --- 5. the same restore under another secret must say so ------------------------
cp -p "$INSTALL/.env" "$WORK/env.orig"
sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$(openssl rand -hex 32)|" "$INSTALL/.env"
if echo restore | in_install bash scripts/restore.sh "$BACKUP" > "$WORK/restore-wrong.log" 2>&1; then
    cp -p "$WORK/env.orig" "$INSTALL/.env"
    fail "a restore under another JWT_SECRET reported success"
fi
cp -p "$WORK/env.orig" "$INSTALL/.env"
grep -q 'JWT_SECRET does not match' "$WORK/restore-wrong.log" || { tail -n 30 "$WORK/restore-wrong.log" >&2; fail "the failed restore did not name the secret"; }
grep -q 'Put the original' "$WORK/restore-wrong.log" || fail "the failed restore did not say how to put it right"
log "a restore under another secret failed and said why"

log "PASS - $RELEASE: installed, set up, backed up, restored"
