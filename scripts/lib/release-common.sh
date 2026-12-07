# shellcheck shell=bash
# Shared by scripts/deploy.sh and scripts/rollback.sh - sourced, never run.
# The image-signature block at the end is install.sh's too (it carries a copy).
# The two carried these definitions and the health wait line for line, and the
# image list once drifted between them (audit 2026-11-08).

REPO_OWNER="${GHCR_OWNER:-phoen-ix}"

# The compose services both scripts roll. Every one runs an image named
# `fileheron-<service>`, so the image list DERIVES from this rather than being a
# second hand-written list beside it: rollback.sh once preflighted all five
# images while rolling only these four, so a missing updater-executor blocked
# rollback entirely.
SERVICES=(backend worker frontend updater-shim)

service_image() {
    printf 'ghcr.io/%s/fileheron-%s' "$REPO_OWNER" "$1"
}

# Never a compose service and never required for a deploy or a rollback: the
# shim pulls it per update (docker/updater-shim/shim.sh) and fails that job
# cleanly if it cannot. Listed so pruning and `list_tags` cover it.
OPTIONAL_IMAGES=(fileheron-updater-executor)

IMAGES=()
for _svc in "${SERVICES[@]}"; do IMAGES+=("fileheron-$_svc"); done
IMAGES+=("${OPTIONAL_IMAGES[@]}")
unset _svc

# Compose derives container names from ${COMPOSE_PROJECT_NAME:-fileheron} (see
# every `container_name:` in docker-compose.yml). Both scripts hardcoded the
# `fileheron-` prefix, so under any other project name - the `fileheron_drill`
# the restore drill uses, the `fileheron_e2e` CI uses, or any self-hoster who
# set one - `docker inspect` returned "missing" for 90 seconds and the script
# exited 1 on a SUCCESSFUL deploy (audit 2026-07-30).
container_name() {
    printf '%s-%s' "${COMPOSE_PROJECT_NAME:-fileheron}" "$1"
}

# Wait up to 90 s for backend and frontend to report healthy. $1 is the log
# prefix. Returns 0 when healthy; on timeout prints the unhealthy ones and the
# last log lines and returns 1.
wait_healthy() {
    local prefix="$1" deadline unhealthy svc status
    echo "[$prefix] waiting for health (up to 90s)"
    deadline=$(($(date +%s) + 90))
    while :; do
        unhealthy=""
        for svc in backend frontend; do
            status="$(docker inspect --format '{{.State.Health.Status}}' "$(container_name "$svc")" 2>/dev/null || echo missing)"
            if [ "$status" != "healthy" ]; then
                unhealthy="$unhealthy $svc=$status"
            fi
        done
        if [ -z "$unhealthy" ]; then
            return 0
        fi
        if [ "$(date +%s)" -gt "$deadline" ]; then
            echo "[$prefix] FAIL: healthcheck timeout -$unhealthy" >&2
            echo "[$prefix] container logs (last 20 lines):" >&2
            docker compose logs --tail=20 backend worker frontend >&2
            return 1
        fi
        sleep 3
    done
}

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
# newer one is refused. `latest` is resolved to the release its signature names,
# and every image must then be signed for that same release. A fork that renamed
# the repository sets SHIM_SIGNER_IDENTITY_RE (the subject cosign verified must
# still name the release); a fork that does not sign sets
# SHIM_REQUIRE_SIGNATURE=false and trusts its registry account alone.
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
# Prints `release vX.Y.Z`, then `REPO sha256:<digest>` per image.
IFS= read -r -d '' FH_VERIFY_SH <<'VERIFIER' || true
set -eu
owner=$1 tag=$2 custom=$3
shift 3
issuer=https://token.actions.githubusercontent.com
identity="https://github.com/$owner/fileHeron/.github/workflows/server-release.yml@refs/tags/"
any_release="^https://github\.com/$owner/fileHeron/\.github/workflows/server-release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+\$"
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
# check REF RELEASE: sets DIGEST to the manifest digest a signature by the
# release workflow covers; RELEASE empty = any release (sets RESOLVED to it).
check() {
    if [ -n "$custom" ]; then
        set -- "$1" "$2" --certificate-identity-regexp "$custom"
    elif [ -n "$2" ]; then
        set -- "$1" "$2" --certificate-identity "$identity$2"
    else
        set -- "$1" "$2" --certificate-identity-regexp "$any_release"
    fi
    if ! cosign verify --certificate-oidc-issuer "$issuer" "$3" "$4" "$1" >"$out" 2>"$err"; then
        echo "$1 carries no valid signature from the release workflow: $(tail -n 1 "$err" | cut -c1-300)" >&2
        return 1
    fi
    tags=$(jq -r '.[] | .optional.Subject // "" | capture("@refs/tags/(?<t>v[0-9]+[.][0-9]+[.][0-9]+)$").t' "$out" 2>/dev/null | sort -u)
    if [ -n "$2" ]; then
        if ! printf '%s\n' "$tags" | grep -qxF "$2"; then
            echo "$1: no verified signature was made for $2" >&2
            return 1
        fi
    else
        RESOLVED=$tags
        if ! is_release "$RESOLVED"; then
            echo "$1: its signatures name no single release (${tags:-none})" >&2
            return 1
        fi
    fi
    DIGEST=$(jq -r '.[0].critical.image."docker-manifest-digest" // ""' "$out" 2>/dev/null || true)
    case "$DIGEST" in
        sha256:*[!0-9a-f]*|"") DIGEST= ;;
        sha256:*) [ ${#DIGEST} -eq 71 ] || DIGEST= ;;
        *) DIGEST= ;;
    esac
    if [ -z "$DIGEST" ]; then
        echo "$1: cosign verified no sha256 digest" >&2
        return 1
    fi
}
release=$tag
if [ "$tag" = latest ]; then
    check "$1:latest" "" || exit 1
    release=$RESOLVED
elif ! is_release "$tag"; then
    echo "$tag is not a release tag (vX.Y.Z or latest), so no signature can be bound to it" >&2
    exit 1
fi
echo "release $release"
for repo in "$@"; do
    check "$repo:$tag" "$release" || exit 1
    echo "$repo $DIGEST"
done
VERIFIER

# fh_verify_release_images TAG REPO...
# Verifies REPO:TAG for every REPO (ghcr.io/<owner>/fileheron-<svc>). Sets
# FH_RELEASE to the vX.Y.Z the signatures name and FH_VERIFIED to one
# `REPO DIGEST` line per image; returns non-zero, the reason on stderr, unless
# every image is signed by the release workflow for that same release.
fh_verify_release_images() {
    local tag="$1" out
    shift
    FH_RELEASE="" FH_VERIFIED=""
    if ! out="$(docker run --rm alpine:3.25.0 sh -c "$FH_VERIFY_SH" fh-verify \
            "${GHCR_OWNER:-phoen-ix}" "$tag" "${SHIM_SIGNER_IDENTITY_RE:-}" "$@")"; then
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
