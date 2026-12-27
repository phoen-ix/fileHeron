#!/usr/bin/env bash
# fileHeron installer - clones (or updates) the repo, generates random
# secrets, writes .env, and brings up the compose stack.
#
# Usage:
#   ./install.sh [--url=https://files.example.com] [--tag=v1.0.0] [--dir=/opt/fileHeron]
#
# Run from a clone of the repository it installs into that clone; fetched on
# its own it clones into --dir (default /opt/fileHeron).
#
# It installs a RELEASE: the images must carry the release workflow's signature
# for it (the in-app updater's policy; SHIM_REQUIRE_SIGNATURE=false, from the
# environment or .env, skips that), the checkout is fast-forwarded to the
# release's tag, and .env pins FH_TAG=vX.Y.Z. A re-run without --tag installs
# what .env pins, and no run installs a version older than the one running.
#
# After the script finishes, visit the https://<your-url>/setup?token=... URL
# it prints to create your first admin account through the web wizard. No more
# shell after install.
set -euo pipefail

APP_URL=""
FH_TAG=""
TAG_GIVEN=0
INSTALL_DIR=""
BACKUP_TIMER="ask"
REPO_URL="https://github.com/phoen-ix/fileHeron.git"

for arg in "$@"; do
    case "$arg" in
        --url=*)   APP_URL="${arg#*=}" ;;
        --tag=*)   FH_TAG="${arg#*=}"; TAG_GIVEN=1 ;;
        --dir=*)   INSTALL_DIR="${arg#*=}" ;;
        --backup=yes|--backup=no) BACKUP_TIMER="${arg#*=}" ;;
        --help|-h)
            cat <<EOF
fileHeron installer

  --url=URL    Public URL the app will be reached at (https://files.example.com).
               If not given, prompts interactively.
  --tag=TAG    Release to install: vX.Y.Z, or latest (the newest stable
               release). Default: latest on a fresh install; a re-run keeps
               the release .env pins. Never older than the running version.
  --dir=DIR    Install directory. Default: the clone this script is run from,
               else /opt/fileHeron (cloned there; it must be empty or absent).

  --backup=yes|no
               Switch the nightly backup on (a systemd timer, needs root or
               sudo). Default: asked at the end when run in a terminal.

A second install on the same host needs its own compose project name; it is
derived from the directory's name, or set COMPOSE_PROJECT_NAME for the run.

After install, visit the printed https://<your-url>/setup?token=... URL for the
admin bootstrap wizard (the token is SETUP_TOKEN in .env).
EOF
            exit 0
            ;;
        *)
            echo "Unknown argument: $arg" >&2
            echo "Run with --help for usage." >&2
            exit 1
            ;;
    esac
done

# ---- where ------------------------------------------------------------
# The clone this script sits in, when it sits in one: `git clone ... && cd ...
# && ./install.sh` used to clone a second copy into /opt/fileHeron and install
# that. Absolute, because the path goes into .env as the updater's host path.
if [ -z "$INSTALL_DIR" ]; then
    _self="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd || true)"
    if [ -n "$_self" ] && [ -d "$_self/.git" ] && [ -f "$_self/docker-compose.yml" ]; then
        INSTALL_DIR="$_self"
    else
        INSTALL_DIR="/opt/fileHeron"
    fi
    unset _self
fi
case "$INSTALL_DIR" in
    /*) ;;
    *) INSTALL_DIR="$PWD/$INSTALL_DIR" ;;
esac
INSTALL_DIR="${INSTALL_DIR%/}"

# ---- preflight -------------------------------------------------------

if ! command -v docker >/dev/null 2>&1; then
    echo "FATAL: docker is not installed. Install Docker Engine first:" >&2
    echo "  https://docs.docker.com/engine/install/" >&2
    exit 1
fi

# The compose file uses the long-form `env_file:` + `required: false`, added in
# Compose 2.24. Older v2 releases reject the file outright, so checking only for
# "compose exists" let the install proceed to a confusing parse error at the
# first `docker compose up` (audit 2026-07-30, docker-8).
if ! docker compose version >/dev/null 2>&1; then
    echo "FATAL: docker compose plugin is missing. Install it:" >&2
    echo "  https://docs.docker.com/compose/install/linux/#install-using-the-repository" >&2
    exit 1
fi

_compose_ver=$(docker compose version --short 2>/dev/null | tr -d 'v')
if [ -n "$_compose_ver" ]; then
    _major=${_compose_ver%%.*}
    _rest=${_compose_ver#*.}
    _minor=${_rest%%.*}
    if [ "${_major:-0}" -lt 2 ] || { [ "${_major:-0}" -eq 2 ] && [ "${_minor:-0}" -lt 24 ]; }; then
        echo "FATAL: Docker Compose >= 2.24 is required (found $_compose_ver)." >&2
        echo "       docker-compose.yml uses env_file: with required: false," >&2
        echo "       which older releases reject outright." >&2
        exit 1
    fi
fi
unset _compose_ver _major _minor _rest

if ! command -v openssl >/dev/null 2>&1; then
    echo "FATAL: openssl is required to generate secrets." >&2
    exit 1
fi

if ! command -v git >/dev/null 2>&1; then
    echo "FATAL: git is required to clone the repository." >&2
    exit 1
fi

# ---- collect APP_URL -------------------------------------------------

if [ -z "$APP_URL" ]; then
    read -rp "Public URL for fileHeron (e.g. https://files.example.com): " APP_URL
fi

if [ -z "$APP_URL" ]; then
    echo "FATAL: APP_URL is required (--url=... or interactive)." >&2
    exit 1
fi

APP_URL="${APP_URL%/}"

# --- BEGIN image signatures (shared) ---------------------------------------
# Byte-identical in install.sh and scripts/lib/release-common.sh: install.sh
# runs before any checkout exists to source from. tests/infra/
# test_deploy_scripts.py fails on any difference between the two.
#
# The updater's policy (docker/updater-shim/shim.sh::verify_image,
# docker/updater-executor/run.py::verify_image_signature) for the paths that
# pull app images without it. server-release.yml signs every image with cosign,
# keyless, and the certificate names that workflow's run on the tag it built:
#   https://github.com/<GHCR_OWNER>/fileHeron/.github/workflows/server-release.yml@refs/tags/<vX.Y.Z>
# A leaked registry token cannot produce that identity, and each image must
# carry the identity of its OWN release, so an older signed image re-tagged as a
# newer one is refused. `latest` is the release its first image's version label
# names - read from the registry, nothing is pulled; a claim, not a proof - and
# every image must then be signed for that release. A fork that renamed the
# repository sets SHIM_SIGNER_IDENTITY_RE, and the certificate must still carry
# the release's tag as its workflow ref; a fork that does not sign sets
# SHIM_REQUIRE_SIGNATURE=false and trusts its registry account alone.
#
# cosign binds the release, on the certificate it verified: the exact identity,
# or beside a fork's regexp `--certificate-github-workflow-ref`. Nothing is read
# from cosign's answer but the digest. The release used to be read from
# `.optional.Subject` there, which cosign 3.1 leaves out: every signed image
# was refused as unsigned, and no release could be installed (2026-12).
#
# cosign runs in alpine:<the shim's tag> with the cosign and jq the shim
# installs (apk, pinned by major), so the host needs nothing but docker.

# 0 unless SHIM_REQUIRE_SIGNATURE is an explicit false/0/no; a typo keeps it on.
fh_signatures_required() {
    case "$(printf '%s' "${SHIM_REQUIRE_SIGNATURE:-true}" | tr '[:upper:]' '[:lower:]')" in
        false|0|no) return 1 ;;
    esac
    return 0
}

# POSIX sh, run inside the verifier container. Args: OWNER TAG IDENTITY_RE REPO...
# Prints `release vX.Y.Z`, then `REPO sha256:<digest>` per image. Exits 3 when
# the registry could not be asked which release `latest` is (a transport
# problem, not a verdict), 1 for every refusal.
IFS= read -r -d '' FH_VERIFY_SH <<'VERIFIER' || true
set -eu
owner=$1 tag=$2 custom=$3
shift 3
issuer=https://token.actions.githubusercontent.com
if ! command -v cosign >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
    apk add --quiet --no-cache "cosign=~3" "jq=~1" >/dev/null 2>&1 \
        || { echo "could not install cosign in the verifier container (apk add cosign=~3 jq=~1)" >&2; exit 1; }
fi
out=$(mktemp) err=$(mktemp)
is_release() {
    case "$1" in
        *[!v0-9.]*) return 1 ;;
    esac
    printf '%s\n' "$1" | grep -qxE 'v[0-9]+\.[0-9]+\.[0-9]+'
}
is_digest() {
    case "$1" in
        sha256:*[!0-9a-f]*|"") return 1 ;;
        sha256:*) [ ${#1} -eq 71 ] ;;
        *) return 1 ;;
    esac
}
# registry PATH WHAT: GET ghcr.io/v2/PATH/WHAT with the anonymous pull token.
registry() {
    wget -qO- --header "Authorization: Bearer $token" \
        --header "Accept: application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json" \
        "https://ghcr.io/v2/$1/$2" 2>>"$err"
}
# named_by_latest REPO: sets NAMED to the version label of REPO:latest, read
# from the registry (manifest, then its config) without pulling the image.
named_by_latest() {
    NAMED=
    path=${1#ghcr.io/}
    token=$(wget -qO- "https://ghcr.io/token?service=ghcr.io&scope=repository:$path:pull" 2>>"$err" | jq -r '.token // ""' 2>/dev/null) || token=
    [ -n "$token" ] || return 3
    manifest=$(registry "$path" manifests/latest) || return 3
    # An image index: the linux/amd64 manifest inside it.
    child=$(printf '%s' "$manifest" | jq -r '[.manifests[]? | select(.platform.os == "linux" and .platform.architecture == "amd64")][0].digest // ""' 2>/dev/null) || child=
    if is_digest "$child"; then
        manifest=$(registry "$path" "manifests/$child") || return 3
    fi
    config=$(printf '%s' "$manifest" | jq -r '.config.digest // ""' 2>/dev/null) || config=
    is_digest "$config" || return 0
    NAMED=$(registry "$path" "blobs/$config" | jq -r '.config.Labels["org.opencontainers.image.version"] // ""' 2>/dev/null) || return 3
}
release=$tag
if [ "$tag" = latest ]; then
    if ! named_by_latest "$1"; then
        echo "could not ask ghcr.io which release $1:latest is: $(tail -n 1 "$err" | cut -c1-300)" >&2
        exit 3
    fi
    release=$NAMED
    if ! is_release "$release"; then
        echo "$1:latest names no release in its version label ('$release')" >&2
        exit 1
    fi
elif ! is_release "$tag"; then
    echo "$tag is not a release tag (vX.Y.Z or latest), so no signature can be bound to it" >&2
    exit 1
fi
identity="https://github.com/$owner/fileHeron/.github/workflows/server-release.yml@refs/tags/$release"
# check REF: sets DIGEST to the manifest digest a signature by the release
# workflow, made for $release, covers.
check() {
    if [ -n "$custom" ]; then
        set -- "$1" --certificate-identity-regexp "$custom" --certificate-github-workflow-ref "refs/tags/$release"
    else
        set -- "$1" --certificate-identity "$identity"
    fi
    ref=$1
    shift
    if ! cosign verify --certificate-oidc-issuer "$issuer" "$@" "$ref" >"$out" 2>"$err"; then
        echo "$ref carries no valid signature from the release workflow for $release: $(tail -n 1 "$err" | cut -c1-300)" >&2
        return 1
    fi
    DIGEST=$(jq -r '.[0].critical.image."docker-manifest-digest" // ""' "$out" 2>/dev/null || true)
    if ! is_digest "$DIGEST"; then
        echo "$ref: cosign verified no sha256 digest" >&2
        return 1
    fi
}
echo "release $release"
for repo in "$@"; do
    check "$repo:$tag" || exit 1
    echo "$repo $DIGEST"
done
VERIFIER

# fh_verify_release_images TAG REPO...
# Verifies REPO:TAG for every REPO (ghcr.io/<owner>/fileheron-<svc>). Sets
# FH_RELEASE to the vX.Y.Z they are signed for and FH_VERIFIED to one
# `REPO DIGEST` line per image; returns non-zero, the reason on stderr, unless
# every image is signed by the release workflow for that same release: 3 when
# the registry could not be asked which release `latest` is, 1 otherwise.
fh_verify_release_images() {
    local tag="$1" out rc=0
    shift
    FH_RELEASE="" FH_VERIFIED=""
    out="$(docker run --rm alpine:3.25.1 sh -c "$FH_VERIFY_SH" fh-verify \
        "${GHCR_OWNER:-phoen-ix}" "$tag" "${SHIM_SIGNER_IDENTITY_RE:-}" "$@")" || rc=$?
    if [ "$rc" != 0 ]; then
        [ "$rc" = 3 ] && return 3
        return 1
    fi
    FH_RELEASE="$(sed -n 's/^release \(v[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)$/\1/p' <<<"$out")"
    FH_VERIFIED="$(grep -E '^[^ ]+ sha256:[0-9a-f]{64}$' <<<"$out" || true)"
    if [ -z "$FH_RELEASE" ] || [ "$(grep -c . <<<"$FH_VERIFIED")" -ne "$#" ]; then
        echo "the signature check answered in an unexpected shape" >&2
        FH_RELEASE="" FH_VERIFIED=""
        return 1
    fi
}

# fh_pull_verified TAG
# Pulls every FH_VERIFIED image BY ITS DIGEST and points REPO:TAG at it, so
# `docker compose up` (pull policy `missing`) runs exactly the verified bytes
# even if the registry re-points the tag in between - run.py::pull_verified.
fh_pull_verified() {
    local repo digest
    while read -r repo digest; do
        [ -n "$repo" ] || continue
        if ! docker pull -q "$repo@$digest" >/dev/null \
                && ! docker image inspect "$repo@$digest" >/dev/null 2>&1; then
            echo "could not pull $repo@$digest" >&2
            return 1
        fi
        docker tag "$repo@$digest" "$repo:$1" || return 1
    done <<<"$FH_VERIFIED"
}
# --- END image signatures (shared) -----------------------------------------

# ---- which release ---------------------------------------------------
# Decided, and its images verified, before anything on the host changes.

# A value from an existing install's .env ('' when there is none).
env_value() {
    local v
    v="$( { grep -E "^$1=" "$INSTALL_DIR/.env" 2>/dev/null || true; } | tail -n 1 | cut -d= -f2-)"
    v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
    printf '%s' "$v"
}

# The environment beats .env, as in docker compose and scripts/deploy.sh. A
# fork sets them in the environment for the first install, and in .env (which
# the stack and the in-app updater read) for good.
_FROM_CALLER=" "
for _k in GHCR_OWNER SHIM_REQUIRE_SIGNATURE SHIM_SIGNER_IDENTITY_RE COMPOSE_PROJECT_NAME; do
    if [ -z "${!_k+set}" ]; then
        printf -v "$_k" '%s' "$(env_value "$_k")"
    else
        _FROM_CALLER+="$_k "
    fi
done
unset _k

# One compose project per install. .env.example names `fileheron`, and
# docker-compose.yml falls back to it, so a second install on a host answered
# to the first one's name: its `docker compose up` recreated the first install's
# containers on the second's settings. The name is the caller's, else what an
# existing .env says, else the install directory's own name; it is written to
# .env below, where every later compose command and script reads it.
if [ -z "$COMPOSE_PROJECT_NAME" ]; then
    COMPOSE_PROJECT_NAME="$(basename "$INSTALL_DIR" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9_\n-' '-')"
    COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME#"${COMPOSE_PROJECT_NAME%%[a-z0-9]*}"}"
    COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-fileheron}"
fi
if ! [[ $COMPOSE_PROJECT_NAME =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
    echo "FATAL: '$COMPOSE_PROJECT_NAME' is not a compose project name (lower-case letters," >&2
    echo "       digits, '-' and '_', starting with a letter or digit)." >&2
    exit 1
fi
export COMPOSE_PROJECT_NAME
# A stack of that name whose database lives elsewhere is another install
# (the data directory, not compose's working-directory label: a stack the
# in-app updater recreated carries /workspace there).
_other="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/mysql"}}{{.Source}}{{end}}{{end}}' \
    "$COMPOSE_PROJECT_NAME-db" 2>/dev/null || true)"
if [ -n "$_other" ] && [ -e "$_other" ] && ! [ "$_other" -ef "$INSTALL_DIR/data/db" ]; then
    echo "FATAL: a fileHeron stack named '$COMPOSE_PROJECT_NAME' already runs on this host, with its" >&2
    echo "       database in $_other. Installing into $INSTALL_DIR under" >&2
    echo "       the same name would take its containers over. Nothing was changed." >&2
    echo "       Give this install its own name and ports, for example:" >&2
    echo "         COMPOSE_PROJECT_NAME=fileheron2 APP_FRONTEND_PORT=8081 APP_BACKEND_PORT=8001 $0 $*" >&2
    exit 1
fi
unset _other

# A re-run without --tag installs what .env pins. It used to write the
# `latest` default over it: a testing-channel host on an unpromoted release
# went back to the older stable one, on a database already migrated past it,
# and the backend crash-looped in `alembic upgrade head` (audit 2026-12, I1-03).
if [ "$TAG_GIVEN" = 0 ]; then
    FH_TAG="$(env_value FH_TAG)"
fi
FH_TAG="${FH_TAG:-latest}"
if [ "$FH_TAG" != latest ] && ! [[ $FH_TAG =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "FATAL: install.sh installs releases: --tag=vX.Y.Z or --tag=latest, not '$FH_TAG'." >&2
    echo "       (scripts/deploy.sh deploys development and local builds.)" >&2
    exit 1
fi

# The published images are built for linux/amd64 only (server-release.yml), and
# on another processor the first sign was `no matching manifest` from a pull,
# after the checkout and .env were already written. Asked of the Docker daemon,
# which is what runs the images; a fork publishes for the platforms it builds.
if [ "${GHCR_OWNER:-phoen-ix}" = phoen-ix ]; then
    _arch="$(docker version --format '{{.Server.Arch}}' 2>/dev/null || true)"
    _arch="${_arch:-$(uname -m)}"
    case "$_arch" in
        amd64|x86_64) ;;
        *)
            echo "FATAL: this server's processor is $_arch. The published fileHeron images run on" >&2
            echo "       x86-64 (Intel/AMD, linux/amd64) only. Nothing was changed." >&2
            exit 1
            ;;
    esac
    unset _arch
fi

INSTALL_SERVICES=(backend worker frontend updater-shim)
REPOS=()
for _svc in "${INSTALL_SERVICES[@]}"; do REPOS+=("ghcr.io/${GHCR_OWNER:-phoen-ix}/fileheron-$_svc"); done
unset _svc

FH_VERIFIED=""
if fh_signatures_required; then
    echo "[install] verifying the image signatures for :$FH_TAG"
    if ! fh_verify_release_images "$FH_TAG" "${REPOS[@]}"; then
        echo "FATAL: not every fileHeron image for :$FH_TAG is signed by the release" >&2
        echo "       workflow for one release, or the check could not run (reason above)." >&2
        echo "       Nothing was changed. Releases before v2.29.0 carry no signature; a" >&2
        echo "       fork that does not sign runs SHIM_REQUIRE_SIGNATURE=false ./install.sh" >&2
        echo "       and sets it in .env as well, trusting its registry account alone." >&2
        exit 1
    fi
    RELEASE="$FH_RELEASE"
    echo "[install] $RELEASE: every image is signed for it by the release workflow"
else
    echo "[install] WARNING: image signature verification is OFF (SHIM_REQUIRE_SIGNATURE=$SHIM_REQUIRE_SIGNATURE):"
    echo "[install] this install trusts the registry account alone"
    RELEASE="$FH_TAG"
    if [ "$FH_TAG" = latest ]; then
        # The release `latest` names, from the image itself.
        if ! docker pull -q "${REPOS[0]}:latest" >/dev/null; then
            echo "FATAL: could not pull ${REPOS[0]}:latest" >&2
            exit 1
        fi
        RELEASE="$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "${REPOS[0]}:latest" 2>/dev/null || true)"
        if ! [[ $RELEASE =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
            echo "FATAL: ${REPOS[0]}:latest names no release ('$RELEASE'); pass --tag=vX.Y.Z." >&2
            exit 1
        fi
    fi
fi

# Never older than the version running: its database may carry migrations the
# older release cannot run on. The in-app updater refuses this too.
_version_lt() {
    local a b i
    IFS=. read -r -a a <<<"${1#v}"
    IFS=. read -r -a b <<<"${2#v}"
    for i in 0 1 2; do
        if ((10#${a[i]} != 10#${b[i]})); then
            ((10#${a[i]} < 10#${b[i]}))
            return
        fi
    done
    return 1
}
RUNNING="$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' \
    "${COMPOSE_PROJECT_NAME:-fileheron}-backend" 2>/dev/null || true)"
if [[ $RUNNING =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] && _version_lt "$RELEASE" "$RUNNING"; then
    echo "FATAL: this host runs $RUNNING; $RELEASE is older, and its database may already" >&2
    echo "       carry $RUNNING's migrations. Nothing was changed. To go back on purpose:" >&2
    echo "       Admin -> System -> Rollback, or scripts/rollback.sh (restore a backup" >&2
    echo "       taken before the update if the release migrated the database)." >&2
    exit 1
fi

# ---- clone / update --------------------------------------------------
# To the release's TAG, never to main: main carries infra changes (database
# and Redis pins) ahead of any release, and bringing the stack up would apply
# them under the released app with no backup taken (audit 2026-12, I1-12).
# The in-app updater moves the checkout the same way.

if [ -d "$INSTALL_DIR/.git" ]; then
    echo "[install] $INSTALL_DIR already exists - fast-forwarding it to $RELEASE"
    git -C "$INSTALL_DIR" fetch --tags
    if ! git -C "$INSTALL_DIR" merge --ff-only "refs/tags/$RELEASE"; then
        echo "FATAL: the checkout in $INSTALL_DIR cannot be fast-forwarded to $RELEASE" >&2
        echo "       (local commits or a diverged branch - see above). Nothing else was changed." >&2
        exit 1
    fi
    if [ "$(git -C "$INSTALL_DIR" rev-parse HEAD)" != "$(git -C "$INSTALL_DIR" rev-parse "refs/tags/$RELEASE^{commit}")" ]; then
        echo "[install] WARNING: the checkout is AHEAD of $RELEASE: docker-compose.yml may carry"
        echo "[install] unreleased infra changes. \`git -C $INSTALL_DIR status\` shows where it is."
    fi
elif [ -e "$INSTALL_DIR" ] && { [ ! -d "$INSTALL_DIR" ] || [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null)" ]; }; then
    echo "FATAL: $INSTALL_DIR exists, is not empty and is not a git checkout." >&2
    echo "Move/remove it or specify a different --dir=." >&2
    exit 1
else
    echo "[install] cloning $REPO_URL into $INSTALL_DIR at $RELEASE"
    git clone "$REPO_URL" "$INSTALL_DIR"
    git -C "$INSTALL_DIR" reset --hard --quiet "refs/tags/$RELEASE"
fi

cd "$INSTALL_DIR"

# ---- secrets generation ---------------------------------------------

if [ ! -f .env ]; then
    # umask FIRST, then copy: `cp` creates the file with the ambient umask, so
    # .env existed world-readable for the whole window in which the secrets were
    # generated into it, and the chmod 600 at the end of the script closed the
    # door after they were already on disk. On a multi-user host that window is
    # the entire install (audit 2026-07-30, ops-12).
    (umask 077; cp .env.example .env)
    chmod 600 .env
    created_env=1
    echo "[install] created .env from .env.example"
else
    created_env=0
    echo "[install] .env already exists - preserving existing values"
fi

# Generate any secret that's still at a placeholder value.
#
# Matched by PREFIX, not by a caller-supplied literal. This used to be called
# with `change_this` for all four keys while .env.example shipped
# `change_me_in_production` and `change_root_password`, so DB_PASSWORD and
# DB_ROOT_PASSWORD were silently never regenerated: a fresh install kept the
# published database credentials, and the backend then refused to boot on the
# DB_PASSWORD placeholder (audit 2026-07-30). Keep this rule in lockstep with
# backend/app/config.py::_PLACEHOLDER_RE.
# `sed -i.bak` writes .env.bak with the ambient umask and it holds the PREVIOUS
# contents - which after the first substitution already includes generated
# secrets. Tighten it as soon as it can exist; it is removed below either way.
_secure_env_files() {
    chmod 600 .env 2>/dev/null || true
    [ -f .env.bak ] && chmod 600 .env.bak 2>/dev/null || true
}

gen_secret() {
    local key="$1"
    local current
    # `|| true`: under pipefail a key the .env lacks made grep's exit 1 the
    # pipeline's, and the assignment ended the script without a word - every
    # re-run over an .env older than SETUP_TOKEN stopped right here, and the
    # append below was unreachable (audit 2026-12).
    current=$( { grep -E "^${key}=" .env || true; } | head -1 | cut -d= -f2-)
    if [ -z "$current" ] || [[ "${current,,}" == change[-_]* ]]; then
        local new_val
        new_val=$(openssl rand -hex 32)
        if grep -qE "^${key}=" .env; then
            sed -i.bak "s|^${key}=.*|${key}=${new_val}|" .env
        else
            echo "${key}=${new_val}" >> .env
        fi
        _secure_env_files
        echo "  generated $key"
    fi
}

echo "[install] generating any missing secrets"
gen_secret DB_PASSWORD
gen_secret DB_ROOT_PASSWORD
gen_secret JWT_SECRET
gen_secret TUS_HOOK_SECRET
# The /setup wizard is anonymous until the first admin exists, and the stack is
# public the moment `compose up` finishes - so the wizard demands this token and
# the URL printed at the end carries it. Harmless on an upgrade: an instance that
# is already set up never asks for it.
gen_secret SETUP_TOKEN

# Pin the updater's host paths to where we ACTUALLY installed, since --dir= may
# not be the default. These must be absolute host paths: the shim hands them to
# `docker run -v`, which the daemon resolves against the host, not the
# container. Left unset, docker-compose.yml falls back to ${PWD} - and the
# updater runs compose from inside a container where PWD is /workspace, so each
# update silently misconfigured the shim it recreated and broke the NEXT update
# (v2.10.1). Rewritten on every run, including upgrades of an existing .env,
# because an instance installed before this may still carry the bad value.
set_env_path() {
    local key="$1" val="$2"
    if grep -qE "^${key}=" .env; then
        sed -i.bak "s|^${key}=.*|${key}=${val}|" .env
    else
        echo "${key}=${val}" >> .env
    fi
    _secure_env_files
}
set_env_path UPDATER_HOST_WORKSPACE "$INSTALL_DIR"
set_env_path UPDATER_HOST_STATE "$INSTALL_DIR/data/updater"
echo "  pinned updater host paths to $INSTALL_DIR"

rm -f .env.bak

# Refuse to continue if any of them somehow survived - booting on a published
# credential is worse than failing the install loudly.
for _k in DB_PASSWORD DB_ROOT_PASSWORD JWT_SECRET TUS_HOOK_SECRET; do
    _v=$(grep -E "^${_k}=" .env | head -1 | cut -d= -f2-)
    if [ -z "$_v" ] || [[ "${_v,,}" == change[-_]* ]]; then
        echo "[install] FATAL: $_k is still at a placeholder value. Aborting." >&2
        exit 1
    fi
done
unset _k _v

set_kv() {
    local key="$1"
    local val="$2"
    if grep -qE "^${key}=" .env; then
        sed -i.bak "s|^${key}=.*|${key}=${val}|" .env
    else
        # Append when the key is absent. An operator upgrading from an older
        # release has an .env predating whatever key this release added, and
        # silently doing nothing here would leave the setting at its code
        # default with no sign of it in the file they read (ops-13).
        echo "${key}=${val}" >> .env
    fi
    _secure_env_files
    rm -f .env.bak
}

set_kv APP_URL "$APP_URL"
set_kv COMPOSE_PROJECT_NAME "$COMPOSE_PROJECT_NAME"
# Ports given for this run (a second install on the host) are the install's.
for _k in APP_FRONTEND_PORT APP_BACKEND_PORT; do
    if [ -n "${!_k:-}" ]; then set_kv "$_k" "${!_k}"; fi
done
unset _k
# The release installed, never `latest`: a plain `docker compose pull` then
# cannot move the app, and the in-app updater has a version to roll back to.
set_kv FH_TAG "$RELEASE"

# Read from the environment for this run only; everything after reads .env.
# Only what the caller really set: on a fresh install the three were read from
# an .env that did not exist yet, and the note fired for every one the example
# gives a value ("SHIM_REQUIRE_SIGNATURE='' came from the environment").
for _k in GHCR_OWNER SHIM_REQUIRE_SIGNATURE SHIM_SIGNER_IDENTITY_RE; do
    if [[ $_FROM_CALLER == *" $_k "* ]] && [ "${!_k}" != "$(env_value "$_k")" ]; then
        echo "[install] NOTE: $_k='${!_k}' came from the environment, but .env says"
        echo "[install] '$(env_value "$_k")' - and the stack and the in-app updater read .env. Set it there."
    fi
done
unset _k

# Harden a fresh .env for production on first install: the example ships
# ENVIRONMENT=production since 2026-11-08 (and compose refuses a .env without
# the key), but COOKIE_SECURE, the WebAuthn RP id and the dev-only seed
# credentials still need setting. On a re-run we leave the operator's .env
# alone (only APP_URL/FH_TAG above are refreshed from the install args).
if [ "$created_env" = 1 ]; then
    # WebAuthn RP ID = the bare host of APP_URL (no scheme, port, or path);
    # passkeys break if it doesn't match the domain the browser sees.
    rp_host="${APP_URL#*://}"; rp_host="${rp_host%%/*}"; rp_host="${rp_host%%:*}"
    set_kv ENVIRONMENT production
    set_kv COOKIE_SECURE true
    set_kv WEBAUTHN_RP_ID "$rp_host"
    # Dev-only seed creds: inert under ENVIRONMENT=production, blanked so a later
    # flip to development can't silently seed a known-password account.
    set_kv TEST_ACCOUNT_EMAIL ""
    set_kv TEST_ACCOUNT_PASSWORD ""
    echo "  hardened .env for production (ENVIRONMENT=production, COOKIE_SECURE=true, WEBAUTHN_RP_ID=$rp_host)"
fi
rm -f .env.bak

chmod 600 .env

# ---- bind-mount dir ownership ----------------------------------------
# backend/worker/tusd all run as UID 1000; the updater-shim + clamav run
# as root. They share data/{updater,uploads,quarantine,files} via bind
# mounts. The footgun: if any of these dirs is MISSING when compose
# starts, the root docker daemon creates the bind-mount source as
# root:root, and the UID-1000 containers can no longer write
# (tusd: "open /data/uploads/...: permission denied"). Pre-create them
# and force UID 1000 here so the app wins from the first compose up.
# (A one-shot privileged container does the chown - saves us from
#  requiring `sudo` in the installer itself.)
echo "[install] ensuring data bind-mount dirs are writable by the app (UID 1000)"
for d in updater uploads quarantine files; do mkdir -p "data/$d"; done
docker run --rm -v "$(pwd)/data:/data" alpine:3.25.1 \
    chown -R 1000:1000 /data/updater /data/uploads /data/quarantine /data/files >/dev/null

# ---- pull + up -d ----------------------------------------------------

# Compose reads FH_TAG from the environment before .env; make both say it.
export FH_TAG="$RELEASE"
if [ -n "$FH_VERIFIED" ]; then
    # By the verified digests, and no `docker compose pull`: it would fetch the
    # tags again and could get other bytes. `up` pulls the infra images, which
    # docker-compose.yml pins by digest.
    echo "[install] pulling the verified images by digest"
    if ! fh_pull_verified "$RELEASE"; then
        echo "FATAL: could not pull the verified images." >&2
        exit 1
    fi
else
    echo "[install] pulling images (tag=$RELEASE)"
    docker compose pull
fi

echo "[install] starting stack"
docker compose up -d

# ---- nightly backup ---------------------------------------------------
# An install had no backup until its operator found the manual step in the
# guide. Offered here; never switched on unasked (it installs systemd units).
UNITS_SCRIPT="$INSTALL_DIR/scripts/ops/install-units.sh"
backup_state="off"
if [ ! -x "$UNITS_SCRIPT" ] || ! command -v systemctl >/dev/null 2>&1; then
    BACKUP_TIMER="unavailable"
elif [ "$BACKUP_TIMER" = ask ]; then
    BACKUP_TIMER="no"
    if [ -t 0 ]; then
        read -rp "Switch the nightly backup on now (03:00, the last 7 kept in $INSTALL_DIR/backups)? [Y/n] " _answer
        case "${_answer:-y}" in [Yy]*) BACKUP_TIMER="yes" ;; esac
        unset _answer
    fi
fi
if [ "$BACKUP_TIMER" = yes ]; then
    _sudo=()
    if [ "$(id -u)" != 0 ]; then _sudo=(sudo); fi
    if ${_sudo[@]+"${_sudo[@]}"} "$UNITS_SCRIPT"; then
        backup_state="on"
    else
        echo "[install] WARNING: the nightly backup could not be switched on (see above)." >&2
    fi
    unset _sudo
fi

cat <<EOF

═══════════════════════════════════════════════════════════════════
  fileHeron $RELEASE is starting.

  Once the backend is healthy (typically ~30s), visit:
    $APP_URL/setup?token=$(grep -E '^SETUP_TOKEN=' .env | head -1 | cut -d= -f2-)

  ...to create your first admin account through the web wizard. The
  token (SETUP_TOKEN in .env) keeps anyone else from claiming the
  instance first; the wizard refuses without it.

  Installed in $INSTALL_DIR as compose project '$COMPOSE_PROJECT_NAME'.
  Operator commands, run in that directory:
    docker compose ps          # service status
    docker compose logs -f     # tail logs
    docker compose down        # stop stack

EOF
case "$backup_state:$BACKUP_TIMER" in
    on:*)
        echo "  Nightly backup: ON (03:00, into $INSTALL_DIR/backups, the last 7 kept)." ;;
    *:unavailable)
        echo "  Nightly backup: OFF. Nothing is backed up until you schedule"
        echo "    $INSTALL_DIR/scripts/backup.sh (operator guide, \"Backups\")." ;;
    *)
        echo "  Nightly backup: OFF. Nothing is backed up until you switch it on:"
        echo "    sudo $UNITS_SCRIPT" ;;
esac
cat <<EOF

  Keep a copy of $INSTALL_DIR/.env somewhere else, now. It holds the key
  (JWT_SECRET) everything encrypted hangs on, and it is deliberately NOT part
  of any backup: without it a restored backup cannot be read.
═══════════════════════════════════════════════════════════════════

EOF
