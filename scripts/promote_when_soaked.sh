#!/usr/bin/env bash
# For the project's TESTING HOST: ask GitHub to promote the pre-release this
# host runs, once it has run it for 48 hours without trouble.
#
#   scripts/promote_when_soaked.sh             # what the timer runs, hourly
#   scripts/promote_when_soaked.sh --dry-run   # say what it would do; ask for nothing
#
# A `v*` tag is published as a pre-release, and `promote-release.yml` makes it
# the stable release once a testing host has run it for 48 h (see
# docs/engineering/releases.md, "Cutting a release"). That run was started by
# hand, with the host's install time typed in. This script starts it: the
# testing host is the one place that knows both things the promotion rests on -
# since when it runs the release, and how those hours went.
#
# It asks only when ALL of these hold, and says which one does not:
#   * the backend runs a release image (`vX.Y.Z`) that GitHub lists as a
#     pre-release;
#   * its container was created at least 48 h ago (an update recreates it, a
#     reboot does not - so this is "running this version since");
#   * every container of the stack is running and healthy, and none was
#     restarted by Docker since it was created;
#   * the app's error log holds no server error and no failed scheduled task
#     since then.
# The workflow checks the release, the 48 h and every image signature again; it
# is the gate. This is what decides to knock.
#
# Exit status, for the unit's OnFailure= alert: 1 the FIRST time a release is
# held back (or the script cannot work at all), 0 otherwise - also for the same
# hold an hour later, so one held release is one mail, not one per hour.
#
# Needs on the host: `gh`, logged in for the user the unit runs as with a token
# that may start workflows; docker compose; the checkout's .env.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

DRY_RUN=0
case "${1:-}" in
    --dry-run) DRY_RUN=1 ;;
    "") ;;
    *) echo "usage: promote_when_soaked.sh [--dry-run]" >&2; exit 2 ;;
esac

# The workflow refuses anything under 48 h; a host may ask for longer, not shorter.
SOAK_HOURS="${PROMOTE_SOAK_HOURS:-48}"
# How long a started run is given before it is asked for again, and how often.
RETRY_HOURS="${PROMOTE_RETRY_HOURS:-6}"
MAX_ASKS=3
WORKFLOW="${PROMOTE_WORKFLOW:-promote-release.yml}"
# systemd's StateDirectory= when run by the unit; a per-user directory by hand.
STATE_DIR="${STATE_DIRECTORY:-${XDG_STATE_HOME:-$HOME/.local/state}/fileheron-promote}"

log() { echo "[promote] $*"; }

# One value out of .env, without sourcing it: everything in there - JWT_SECRET,
# the database root password - would otherwise ride in the environment of every
# command below, `gh` included.
env_value() {
    local v
    v="$( { grep -E "^$1=" .env 2>/dev/null || true; } | tail -n 1 | cut -d= -f2-)"
    v="${v%\"}"; v="${v#\"}"
    printf '%s' "$v"
}

# hold KEY MESSAGE - this release is not promoted now. Exit 1 the first time
# KEY is seen, so the unit fails once and its OnFailure= alert goes out once;
# exit 0 while the same hold lasts.
hold() {
    local key="$1" msg="$2"
    if [ "$DRY_RUN" = 1 ]; then
        log "would hold: $msg"
        exit 0
    fi
    mkdir -p "$STATE_DIR"
    if [ "$(cat "$STATE_DIR/held" 2>/dev/null || true)" = "$key" ]; then
        log "still held: $msg"
        exit 0
    fi
    printf '%s\n' "$key" > "$STATE_DIR/held"
    echo "[promote] HELD: $msg" >&2
    exit 1
}

if ! [[ $SOAK_HOURS =~ ^[0-9]+$ ]] || [ "$SOAK_HOURS" -lt 48 ]; then
    hold "config:soak" "PROMOTE_SOAK_HOURS is '$SOAK_HOURS'; it must be a number of hours, 48 or more"
fi

# --- which release runs here, and since when ---------------------------------
CID="$(docker compose ps -q backend 2>/dev/null | head -n 1 || true)"
if [ -z "$CID" ]; then
    log "no backend container - nothing to judge (a stopped stack is not this script's alarm)"
    exit 0
fi
TAG="$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' "$CID")"
if ! [[ $TAG =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    log "the backend runs '${TAG:-an unlabelled build}', not a release - nothing to promote"
    exit 0
fi

REPO="${PROMOTE_REPO:-}"
if [ -z "$REPO" ]; then
    url="$(git -C "$ROOT" remote get-url origin 2>/dev/null || true)"
    REPO="$(sed -E -n 's#^(https://github\.com/|git@github\.com:)([^/]+/[^/]+)/?$#\2#p' <<<"$url")"
    REPO="${REPO%.git}"
fi
[ -n "$REPO" ] || hold "config:repo" "cannot tell which GitHub repository to ask: set PROMOTE_REPO=owner/name (origin is '${url:-unset}')"

command -v gh >/dev/null 2>&1 || hold "config:gh" "gh is not installed (or not on PATH) for $(id -un)"
gh auth token >/dev/null 2>&1 || hold "config:auth" "gh is not logged in for $(id -un): gh auth login, with a token that may start workflows"

# A failed read is GitHub being out of reach more often than anything else:
# say so and try again next hour, without an alert.
if ! release="$(gh release view "$TAG" --repo "$REPO" --json isDraft,isPrerelease \
        --jq '"\(.isDraft) \(.isPrerelease)"' 2>&1)"; then
    log "could not read the release $TAG of $REPO (${release##*$'\n'}) - trying again next time"
    exit 0
fi
if [ "$release" != "false true" ]; then
    log "$TAG is not a pre-release (promoted already, or a draft) - nothing to do"
    [ "$DRY_RUN" = 1 ] || rm -f "$STATE_DIR/held" "$STATE_DIR/asked"
    exit 0
fi

created="$(docker inspect -f '{{.Created}}' "$CID")"
installed_epoch="$(date -u -d "$created" +%s)"
# The form promote-release.yml accepts: whole seconds, UTC, a trailing Z.
INSTALLED_AT="$(date -u -d "@$installed_epoch" +%Y-%m-%dT%H:%M:%SZ)"
now="$(date -u +%s)"
ran=$((now - installed_epoch))
ran_h=$((ran / 3600))
# Five minutes past the mark: the workflow reads its own clock a little later
# and must not find 47 h 59 min.
if [ "$ran" -lt $((SOAK_HOURS * 3600 + 300)) ]; then
    log "$TAG runs here since $INSTALLED_AT (${ran_h} h); the soak is ${SOAK_HOURS} h - waiting"
    exit 0
fi

BY_HAND="promote by hand if this is not the release's doing: gh workflow run $WORKFLOW --repo $REPO -f tag=$TAG -f installed_at=$INSTALLED_AT"

# --- how those hours went ------------------------------------------------------
bad="$(docker compose ps -a --format '{{.Service}} state={{.State}} health={{.Health}}' \
    | grep -vE 'state=running health=(healthy)?$' || true)"
[ -z "$bad" ] || hold "$TAG:health" \
    "$TAG has run ${ran_h} h, but not every container is running and healthy: $(tr '\n' ' ' <<<"$bad")- $BY_HAND"

restarted="$(docker compose ps -q | xargs -r docker inspect -f '{{.Name}} {{.RestartCount}}' \
    | awk '$2 > 0 { printf "%s (%sx) ", substr($1, 2), $2 }')"
[ -z "$restarted" ] || hold "$TAG:restarts" \
    "$TAG has run ${ran_h} h, but Docker restarted ${restarted}since then - $BY_HAND"

DB_USER="$(env_value DB_USER)"
DB_PASSWORD="$(env_value DB_PASSWORD)"
DB_NAME="$(env_value DB_NAME)"
since="$(date -u -d "@$installed_epoch" '+%Y-%m-%d %H:%M:%S')"
# Server errors (5xx) and failed scheduled tasks (recorded with status 500).
if ! errors="$(MYSQL_PWD="$DB_PASSWORD" docker compose exec -T -e MYSQL_PWD db \
        mariadb -u"${DB_USER:-fileheron_app}" -N -B \
        -e "SELECT COUNT(*) FROM error_log WHERE status_code >= 500 AND created_at >= '$since'" \
        "${DB_NAME:-fileheron}" 2>/dev/null | tr -d '\r')" || ! [[ $errors =~ ^[0-9]+$ ]]; then
    hold "$TAG:errors-unread" "$TAG has run ${ran_h} h, but its error log could not be read - $BY_HAND"
fi
[ "$errors" -eq 0 ] || hold "$TAG:errors" \
    "$TAG has run ${ran_h} h, but its error log holds $errors server error(s) or failed task(s) since $INSTALLED_AT (Admin > Error log) - $BY_HAND"

# --- knock ---------------------------------------------------------------------
a_tag="" a_when=0 a_count=0
if [ -f "$STATE_DIR/asked" ]; then
    read -r a_tag a_when a_count < "$STATE_DIR/asked" || true
fi
if [ "$a_tag" != "$TAG" ] || ! [[ $a_when =~ ^[0-9]+$ ]] || ! [[ $a_count =~ ^[0-9]+$ ]]; then
    a_when=0
    a_count=0
fi
if [ "$a_count" -gt 0 ] && [ $((now - a_when)) -lt $((RETRY_HOURS * 3600)) ]; then
    log "asked for $TAG at $(date -u -d "@$a_when" +%Y-%m-%dT%H:%MZ); it is still a pre-release - the run may be under way, asking again after ${RETRY_HOURS} h"
    exit 0
fi
[ "$a_count" -lt "$MAX_ASKS" ] || hold "$TAG:asked" \
    "asked $a_count times to promote $TAG and it is still a pre-release - look at the runs: gh run list --workflow $WORKFLOW --repo $REPO"

if [ "$DRY_RUN" = 1 ]; then
    log "would ask: gh workflow run $WORKFLOW --repo $REPO -f tag=$TAG -f installed_at=$INSTALLED_AT (ran ${ran_h} h, no server error)"
    exit 0
fi
if ! out="$(gh workflow run "$WORKFLOW" --repo "$REPO" -f tag="$TAG" -f installed_at="$INSTALLED_AT" 2>&1)"; then
    hold "$TAG:dispatch" "GitHub refused to start $WORKFLOW for $TAG: ${out##*$'\n'}"
fi
mkdir -p "$STATE_DIR"
printf '%s %s %s\n' "$TAG" "$now" "$((a_count + 1))" > "$STATE_DIR/asked"
rm -f "$STATE_DIR/held"
log "asked GitHub to promote $TAG: installed here $INSTALLED_AT, ran ${ran_h} h with every container healthy and no server error"
