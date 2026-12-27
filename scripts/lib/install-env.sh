# shellcheck shell=bash
# Shared by scripts/backup.sh and scripts/restore.sh - sourced, never run.
# Which install a script acts on: its settings, and the compose project they
# name. install.sh carries the same two rules (it runs before a checkout
# exists to source from).

# fh_load_env FILE
# Reads FILE (.env) into the environment without overriding anything the caller
# exported: the environment beats .env, as in docker compose, install.sh and
# scripts/deploy.sh. backup.sh and restore.sh sourced it unconditionally, so a
# project name set for one run was silently replaced by .env's - and
# .env.example ships `fileheron`, the name of the first install on any host.
fh_load_env() {
    local file="$1" caller
    [ -f "$file" ] || return 0
    # `declare -g`: inside a function a bare declare would make them locals.
    caller="$(export -p | sed 's/^declare -x /declare -gx /')"
    set -a
    # shellcheck disable=SC1090
    . "$file"
    set +a
    eval "$caller"
}

# fh_require_own_stack WHO ROOT
# Says which compose project WHO is about to act on, and returns 1 when that
# project's database container keeps its data somewhere other than ROOT/data/db:
# it is then another install's stack. Two installs on one host both answered to
# `fileheron` unless the operator had named the second, and restore.sh would
# have stopped the first one and wiped its files. The data directory, not the
# compose working-directory label: a stack the in-app updater recreated carries
# /workspace there. A source this host cannot see (a remote Docker daemon) is
# not judged.
fh_require_own_stack() {
    local who="$1" root="$2" project db src
    project="${COMPOSE_PROJECT_NAME:-fileheron}"
    export COMPOSE_PROJECT_NAME="$project"
    db="$project-db"
    echo "[$who] compose project '$project' (database container $db), install directory $root"
    src="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Source}}{{end}}{{end}}' "$db" 2>/dev/null || true)"
    if [ -n "$src" ] && [ -e "$src" ] && ! [ "$src" -ef "$root/data/db" ]; then
        echo "[$who] FATAL: the stack named '$project' on this host is not this install: its" >&2
        echo "[$who]        database lives in $src, not in $root/data/db." >&2
        echo "[$who]        Nothing was changed. Set COMPOSE_PROJECT_NAME in $root/.env to the" >&2
        echo "[$who]        name this install's stack runs under (docker compose ls)." >&2
        return 1
    fi
}
