#!/usr/bin/env bash
# Installs the nightly backup - and, with --drill, the weekly restore drill -
# as systemd timers for THIS install, and switches them on.
#
#   sudo scripts/ops/install-units.sh [--drill]
#
# The unit files beside this script are templates. They used to carry one
# server's user and path and had to be edited by hand before `cp`; a fresh
# install therefore had no backup until its operator found that step. Filled in
# here: the install directory (where this script lives), its owner as the user
# the jobs run as, and the compose project from .env as the unit names' prefix,
# so two installs on one server do not overwrite each other's units.
#
# Installed units are COPIES: after an upgrade that changes a template, run this
# again. `--to=DIR` writes the units into DIR and stops there (no systemctl) -
# to read them before installing, and for the tests.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

DRILL=0
TARGET=/etc/systemd/system
ONLY_RENDER=0
for arg in "$@"; do
    case "$arg" in
        --drill) DRILL=1 ;;
        --to=*) TARGET="${arg#*=}"; ONLY_RENDER=1 ;;
        --help|-h) sed -n '2,5p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown argument: $arg (--drill, --to=DIR)" >&2; exit 2 ;;
    esac
done

PROJECT="$( { grep -E '^COMPOSE_PROJECT_NAME=' "$ROOT/.env" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2- | tr -d '"'"'"'"')"
PROJECT="${PROJECT:-fileheron}"
if ! [[ $PROJECT =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "FATAL: COMPOSE_PROJECT_NAME in $ROOT/.env ('$PROJECT') is not a compose project name." >&2
    exit 1
fi
RUN_USER="$(stat -c %U "$ROOT")"
RUN_GROUP="$(stat -c %G "$ROOT")"
if [ "$RUN_USER" = UNKNOWN ] || [ "$RUN_GROUP" = UNKNOWN ]; then
    echo "FATAL: $ROOT is owned by a uid/gid with no name on this server." >&2
    exit 1
fi
case "$ROOT" in
    *[[:space:]%]*) echo "FATAL: systemd unit paths cannot hold the spaces or '%' in $ROOT." >&2; exit 1 ;;
esac

if [ "$ONLY_RENDER" = 0 ] && [ "$(id -u)" != 0 ]; then
    echo "Run it as root: sudo $0 $*" >&2
    exit 1
fi

UNITS=(backup.service backup.timer alert-failure@.service)
TIMERS=("$PROJECT-backup.timer")
if [ "$DRILL" = 1 ]; then
    UNITS+=(restore-drill.service restore-drill.timer)
    TIMERS+=("$PROJECT-restore-drill.timer")
fi

mkdir -p "$TARGET"
for unit in "${UNITS[@]}"; do
    # `|` cannot occur in a user name, and a path with one was refused above
    # only if it also held a space; escape it and `&` for sed's replacement.
    esc_root="$(printf '%s' "$ROOT" | sed 's/[|&\\]/\\&/g')"
    # Settings only: a comment that explains the placeholders keeps them.
    sed -e "/^#/!s|@INSTALL_DIR@|$esc_root|g" -e "/^#/!s|@USER@|$RUN_USER|g" -e "/^#/!s|@GROUP@|$RUN_GROUP|g" \
        -e "/^#/!s|@PROJECT@|$PROJECT|g" "$SCRIPT_DIR/fileheron-$unit" > "$TARGET/$PROJECT-$unit"
    if grep -q '^[^#].*@[A-Z_]*@' "$TARGET/$PROJECT-$unit"; then
        echo "FATAL: $TARGET/$PROJECT-$unit still holds a placeholder." >&2
        exit 1
    fi
    chmod 644 "$TARGET/$PROJECT-$unit"
done
echo "[units] wrote ${UNITS[*]/#/$PROJECT-} to $TARGET (install $ROOT, user $RUN_USER, project $PROJECT)"
[ "$ONLY_RENDER" = 1 ] && exit 0

if ! command -v rsync >/dev/null 2>&1; then
    echo "[units] NOTE: rsync is not installed; scripts/backup.sh needs it (e.g. apt install rsync)."
fi
systemctl daemon-reload
systemctl enable --now "${TIMERS[@]}"
systemctl list-timers --no-pager "${TIMERS[@]}" || true
echo "[units] the first backup runs tonight; run one now with: systemctl start $PROJECT-backup.service"
