#!/usr/bin/env bash
# fileHeron production deploy - pulls SemVer-tagged images from GHCR,
# with a source-build fallback for hosts that need to bootstrap before
# any release exists or want to ship a hotpatch ahead of cutting a
# release.
#
# Image source priority:
#   1. `FH_TAG` from the ENVIRONMENT, which beats .env (matching docker
#      compose's own precedence). `FH_TAG=v1.2.3 scripts/deploy.sh` works.
#   2. `FH_TAG` from `.env`.
#   3. Otherwise pulls `:latest` (the newest PROMOTED release - promote-release.yml moves it).
#
# A release (`vX.Y.Z`, or `latest`, which names one) is deployed only once
# every image carries the release workflow's signature for that one release -
# the in-app updater's policy, lib/release-common.sh - and is then pulled BY
# THE VERIFIED DIGEST. Anything else exits 4 with nothing pulled or changed.
# `dev-*` builds are never signed as a release, so they exit 4 too.
# SHIM_REQUIRE_SIGNATURE=false (in .env: a fork that does not sign) skips the
# check and pulls by tag, trusting the registry account alone.
#
# If the pull fails:
#   - and every image is already local (at the verified digest, or at that
#     tag with the check off), it proceeds with those and builds nothing (the
#     normal case for retrying a deploy);
#   - and FH_TAG is a published tag, it FAILS (exit 3) rather than building.
#     A source build is not that release, and tagging it as one would
#     overwrite the image rollback depends on;
#   - otherwise it falls back to building from source, which is what makes
#     bootstrapping a host before any release exists possible. Local builds
#     don't get sticky - the next deploy tries GHCR again.
#
# Rollback: scripts/rollback.sh <previous-tag>
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT"

# Surface .env so FH_TAG (and friends) reach this script. compose reads
# .env directly; we read it for our own awareness when logging.
#
# A caller-supplied FH_TAG MUST win over .env. `set -o allexport` + `.` assigns
# unconditionally, so sourcing clobbered it and `FH_TAG=v2.15.0 scripts/deploy.sh`
# silently deployed whatever .env already said - a no-op that reports success,
# which is the worst possible failure for a deploy tool. The header three lines
# up has promised env-beats-.env since this script was written, and docker
# compose itself resolves it that way (shell environment beats the .env file),
# so the script disagreed with both its own documentation and the tool it drives.
FH_TAG_FROM_CALLER="${FH_TAG-}"
FH_TAG_CALLER_SET="${FH_TAG+set}"
unset FH_TAG # so FH_TAG_FROM_DOTENV below is .env's own value, not the caller's

if [ -f .env ]; then
    set -o allexport
    # shellcheck disable=SC1091
    . ./.env
    set +o allexport
fi

# `+set` not `-n`: an exported-but-EMPTY FH_TAG is a caller value too (it comes
# out of `FH_TAG="$(some_lookup)"` returning nothing), and collapsing it into
# "unset" silently fell through to .env. Empty or unset deploys `latest`.
# Capture what .env said BEFORE the override, or the drift check below compares
# the caller's value against itself and can never fire.
FH_TAG_FROM_DOTENV="${FH_TAG:-}"
if [ -n "${FH_TAG_CALLER_SET:-}" ]; then
    FH_TAG="$FH_TAG_FROM_CALLER"
fi
FH_TAG="${FH_TAG:-latest}"
export FH_TAG

# The caller's tag is NOT written to .env, and .env is what everything else
# reads: the documented `docker compose up -d` would revert the stack, and
# updater-executor's read_current_tag() uses it as the auto-rollback anchor - so
# a failed in-app update would roll to a version this host was never running.
# Persisting it here would be a surprising side effect of a deploy, so say so
# instead and let the operator decide.
# docker-compose.yml has no FH_TAG default, so a .env without one makes every
# later `docker compose` call refuse to run.
if [ -f .env ] && [ -z "$FH_TAG_FROM_DOTENV" ]; then
    echo "[deploy] NOTE: .env sets no FH_TAG, and docker compose refuses to run"
    echo "[deploy] without one. Add FH_TAG=$FH_TAG to .env."
elif [ -f .env ] && [ "$FH_TAG" != "$FH_TAG_FROM_DOTENV" ]; then
    echo "[deploy] NOTE: deploying :$FH_TAG but .env resolves to :$FH_TAG_FROM_DOTENV"
    echo "[deploy] A later 'docker compose up -d' would revert to that, and the"
    echo "[deploy] in-app updater reads it as the rollback anchor. Update .env"
    echo "[deploy] if this deploy is meant to stick."
fi

# Shared with rollback.sh: REPO_OWNER, SERVICES, IMAGES, service_image,
# container_name, wait_healthy; and with install.sh the signature check
# (fh_signatures_required, fh_verify_release_images, fh_pull_verified).
# shellcheck source=lib/release-common.sh
. "$SCRIPT_DIR/lib/release-common.sh"

echo "[deploy] target tag: $FH_TAG"

# Is this a tag GHCR is expected to serve? That is the whole question, because
# it decides whether a failed pull is "the registry is having a moment" or
# "there is nothing published under this name and building is the point".
#
# `latest` belongs here and missing it was a real hole: it is a CI-maintained
# alias (promote-release.yml moves it), it is the SHIPPED DEFAULT
# (.env.example, install.sh), and it is exempt from the prune below - so on a
# stock self-host it is the ONLY local rollback anchor there is. A guard that
# protected `vX.Y.Z` and not `latest` protected the configuration almost nobody
# runs and left the default one exposed. `dev-<sha>` is published too.
is_published_tag() {
    case "$1" in
        latest|dev-*) return 0 ;;
    esac
    [[ $1 =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

PULL_OK=true
if is_published_tag "$FH_TAG" && fh_signatures_required; then
    # Before this, every scripted deploy ran whatever GHCR served under the tag -
    # including the updater-shim, which holds the docker socket - so a leaked
    # registry token, the threat signing exists for, owned it (audit 2026-12).
    case "$FH_TAG" in
        dev-*)
            echo "[deploy] FATAL: $FH_TAG is a development build. It is signed for a branch," >&2
            echo "[deploy] never for a release tag, so the in-app updater refuses it too." >&2
            echo "[deploy] To deploy it anyway, trusting the registry account alone:" >&2
            echo "[deploy]   SHIM_REQUIRE_SIGNATURE=false FH_TAG=$FH_TAG scripts/deploy.sh" >&2
            exit 4
            ;;
    esac
    REPOS=()
    for svc in "${SERVICES[@]}"; do REPOS+=("$(service_image "$svc")"); done
    echo "[deploy] verifying the signatures of ${REPOS[*]} at :$FH_TAG"
    verify_rc=0
    fh_verify_release_images "$FH_TAG" "${REPOS[@]}" || verify_rc=$?
    if [ "$verify_rc" = 3 ]; then
        echo "[deploy] FATAL: the registry could not be asked which release :$FH_TAG is" >&2
        echo "[deploy] (reason above). Nothing was pulled or changed. Refusing to build" >&2
        echo "[deploy] from source: a local build is NOT that release, and tagging it so" >&2
        echo "[deploy] would overwrite the published image rollback depends on." >&2
        exit 3
    fi
    if [ "$verify_rc" != 0 ]; then
        echo "[deploy] FATAL: not every image for :$FH_TAG is signed by the release workflow" >&2
        echo "[deploy] for one release, or the check could not run (reason above)." >&2
        echo "[deploy] Nothing was pulled or changed. Releases before v2.29.0 carry no" >&2
        echo "[deploy] signature; a fork that does not sign sets SHIM_REQUIRE_SIGNATURE=false" >&2
        echo "[deploy] in .env and then trusts its registry account alone." >&2
        exit 4
    fi
    echo "[deploy] signed for $FH_RELEASE by the release workflow; pulling by digest"
    if ! fh_pull_verified "$FH_TAG"; then
        echo "[deploy] FATAL: could not pull the verified images for :$FH_TAG, and not" >&2
        echo "[deploy] every one is present locally at its verified digest. Refusing to" >&2
        echo "[deploy] build from source: a local build is NOT that release, and tagging" >&2
        echo "[deploy] it so would overwrite the published image rollback depends on." >&2
        exit 3
    fi
else
    if is_published_tag "$FH_TAG"; then
        echo "[deploy] WARNING: image signature verification is OFF (SHIM_REQUIRE_SIGNATURE=${SHIM_REQUIRE_SIGNATURE:-}):"
        echo "[deploy] this deploy trusts the registry account alone"
    fi
    echo "[deploy] pulling images from ghcr.io/$REPO_OWNER/*:$FH_TAG"
    if ! docker compose pull "${SERVICES[@]}" 2>&1; then
        PULL_OK=false
    fi
fi

# Only the unverified path gets here with a failed pull: the verified one
# exited above or has every image.
if [ "$PULL_OK" = "false" ] && is_published_tag "$FH_TAG"; then
    # A published tag must come from GHCR. If every image is already here at it,
    # a transient registry failure needs nothing at all - retrying a deploy of a
    # tag you already have is the common case, and it is why this branch exists.
    HAVE_ALL=true
    for svc in "${SERVICES[@]}"; do
        if ! docker image inspect "$(service_image "$svc"):$FH_TAG" >/dev/null 2>&1; then
            HAVE_ALL=false
        fi
    done
    if [ "$HAVE_ALL" = "true" ]; then
        echo "[deploy] GHCR pull failed, but every image is already local at :$FH_TAG"
        echo "[deploy] proceeding with the images on disk - NOT rebuilding"
        PULL_OK=true
    else
        # The fallback tags its build `ghcr.io/<owner>/fileheron-<svc>:$FH_TAG`,
        # i.e. it overwrites the published image UNDER ITS OWN NAME. Destructive
        # twice over: the running stack silently becomes working-tree code
        # wearing a published label, and the genuine image - the only local
        # thing rollback.sh can return to - is gone. One flaky pull is all it
        # takes. Requiring ALL FOUR also stops a partial pull rolling a
        # mixed-version stack.
        echo "[deploy] FATAL: could not pull published tag :$FH_TAG from GHCR," >&2
        echo "[deploy] and not every image is present locally at it." >&2
        echo "[deploy] Refusing to build from source: a local build is NOT that" >&2
        echo "[deploy] release, and tagging it so would overwrite the published" >&2
        echo "[deploy] image that rollback depends on." >&2
        echo "[deploy] Fix registry access and retry, or deploy under a local tag" >&2
        echo "[deploy] (e.g. FH_TAG=local-\$(git rev-parse --short=12 HEAD))." >&2
        exit 3
    fi
fi

# Everything below is the NON-published-tag path, and it deliberately has no
# short-circuit. A `local-*` tag can never be pulled, so `PULL_OK` is always
# false for it - short-circuiting on "the images are already here" would mean
# run 1 builds, run 2 silently ships run 1's binaries, and every edit after that
# never reaches the stack while the tool prints "done". That is the same
# deploys-the-wrong-thing-and-reports-success failure this file exists to
# prevent, and it would falsify the header's "local builds don't get sticky".

if [ "$PULL_OK" = "false" ]; then
    echo "[deploy] GHCR pull failed - falling back to local build"
    echo "[deploy] (this is normal on first bootstrap before any v* tag"
    echo "[deploy]  has been published; once a release is cut, subsequent"
    echo "[deploy]  deploys will pull from GHCR cleanly)"
    SHA="$(git rev-parse --short=12 HEAD)"
    # Use the prod Dockerfiles explicitly - the dev compose's Dockerfile.dev
    # has --reload / vite-dev CMDs that would be wrong for prod.
    docker build -f docker/backend/Dockerfile \
        --build-arg "FH_VERSION=local-$SHA" --build-arg "FH_GIT_SHA=$SHA" \
        -t "ghcr.io/$REPO_OWNER/fileheron-backend:$FH_TAG" .
    docker tag "ghcr.io/$REPO_OWNER/fileheron-backend:$FH_TAG" \
        "ghcr.io/$REPO_OWNER/fileheron-worker:$FH_TAG"
    docker build -f docker/frontend/Dockerfile \
        --build-arg "FH_VERSION=local-$SHA" --build-arg "FH_GIT_SHA=$SHA" \
        -t "ghcr.io/$REPO_OWNER/fileheron-frontend:$FH_TAG" .
    docker build -f docker/updater-shim/Dockerfile \
        --build-arg "FH_VERSION=local-$SHA" --build-arg "FH_GIT_SHA=$SHA" \
        -t "ghcr.io/$REPO_OWNER/fileheron-updater-shim:$FH_TAG" .
    docker build -f docker/updater-executor/Dockerfile \
        --build-arg "FH_VERSION=local-$SHA" --build-arg "FH_GIT_SHA=$SHA" \
        -t "ghcr.io/$REPO_OWNER/fileheron-updater-executor:$FH_TAG" .
fi

echo "[deploy] rolling services"
docker compose up -d "${SERVICES[@]}"

wait_healthy deploy || exit 1
echo "[deploy] healthy"

echo "[deploy] pruning old GHCR-namespaced images (keep last 5 per repo)"
for img in "${IMAGES[@]}"; do
    # `grep -v` exits 1 when it filters everything away, and under
    # `set -o pipefail` that killed the whole script - AFTER a fully successful
    # deploy, so it printed "healthy" and then exited 1 with no "done" line.
    # Reached whenever a repo has no local images (the executor's normal state)
    # or only a `latest` row (a stock fresh self-host). Same in rollback.sh.
    OLD=$(docker images "ghcr.io/$REPO_OWNER/$img" --format '{{.Tag}} {{.CreatedAt}}' \
        | { grep -v '^latest ' || true; } \
        | sort -k2 \
        | head -n -5 \
        | awk '{print $1}')
    for t in $OLD; do
        docker rmi "ghcr.io/$REPO_OWNER/$img:$t" >/dev/null 2>&1 || true
        echo "  pruned ghcr.io/$REPO_OWNER/$img:$t"
    done
done

echo "[deploy] done - running on FH_TAG=$FH_TAG"
echo "[deploy] rollback: scripts/rollback.sh <previous-tag>"
