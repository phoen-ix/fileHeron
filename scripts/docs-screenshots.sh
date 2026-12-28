#!/usr/bin/env bash
# Regenerate the docs screenshots: build the prod images, start a throwaway
# stack under its own compose project, run the docs tour (e2e/docs/) against
# it, tear everything down again.
#
#   scripts/docs-screenshots.sh [outdir]      # default: docs/screenshots
#
# PORT_BASE (default 24300, fileHeron's block on the fleet's VM): the SPA on
# 127.0.0.1:PORT_BASE, the API on +3.
# COMPOSE_PROJECT_NAME (default fileheron_docs): must end in _e2e or _docs, never
# `fileheron` (what compose calls a checkout's live stack). ARTIFACTS: where
# Playwright's test results go (default: a temp dir).
#
# Like the e2e stack it bind-mounts this checkout's data/, so it refuses to
# start on top of a data/ that holds anything (a local instance) and empties
# what it wrote on the way out. Node + `npm ci` in e2e/ are the caller's.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$ROOT/docs/screenshots}"
OUT="$(mkdir -p "$OUT" && cd "$OUT" && pwd)"
cd "$ROOT"
ARTIFACTS="${ARTIFACTS:-$(mktemp -d)}"
mkdir -p "$ARTIFACTS"
PORT_BASE="${PORT_BASE:-24300}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-fileheron_docs}"

# shellcheck source=lib/throwaway-stack.sh
. "$ROOT/scripts/lib/throwaway-stack.sh"
throwaway_stack_guards docs-screenshots

export APP_FRONTEND_PORT="$PORT_BASE" APP_BACKEND_PORT="$((PORT_BASE + 3))"
# Shown on the General settings page; the demo domain, whatever the port.
export APP_URL=https://files.heron-demo.example
# What an install has: .env.example sets the brand's spelling, the compose
# default is the code name - the public pages head with this name.
export APP_NAME="file:Heron"
# Compose requires these (${VAR:?}); test-only values.
export DB_ROOT_PASSWORD=docs-root-not-a-secret DB_PASSWORD=docs-db-not-a-secret
export JWT_SECRET=docs-jwt-secret-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export TUS_HOOK_SECRET=docs-tus-secret-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
# Compose requires it (${FH_TAG:?}); the images are built from this checkout.
export FH_TAG=latest
# The base file has no fallback for it (${ENVIRONMENT:?}); the e2e overlay
# sets development on backend + worker itself.
export ENVIRONMENT=development
# The admin overview shows the version; the newest release tag, not 0.0.0-dev.
DOCS_FH_VERSION="$(git describe --tags --abbrev=0 --match 'v[0-9]*.[0-9]*.[0-9]*' 2>/dev/null || echo 0.0.0-dev)"
export DOCS_FH_VERSION

# Absolute paths: the tour runs from e2e/, and the EXIT trap's teardown calls
# this after that cd (scripts/e2e.sh has the same reason).
compose() {
  docker compose -f "$ROOT/docker-compose.yml" -f "$ROOT/docker-compose.e2e.yml" -f "$ROOT/docker-compose.docs.yml" "$@"
}
export STACK_LOG_TAIL=200  # read by throwaway_teardown
trap throwaway_teardown EXIT
throwaway_prepare_data
# No clamav (AV_SKIP) and no updater-shim.
compose up -d --build --wait db redis backend worker tusd frontend

cd e2e
E2E_BASE_URL="http://localhost:$PORT_BASE" \
  DOCS_SCREENSHOT_DIR="$OUT" \
  DOCS_ADMIN_EMAIL=anna.berger@heron-demo.example \
  DOCS_ADMIN_PASSWORD='AdminPass123!' \
  DOCS_DB_CONTAINER="$COMPOSE_PROJECT_NAME-db" \
  E2E_BACKEND_CONTAINER="$COMPOSE_PROJECT_NAME-backend" \
  npx playwright test -c playwright.docs.config.ts --output "$ARTIFACTS/test-results"
echo "docs-screenshots: $(find "$OUT" -name '*.png' | wc -l) PNGs in $OUT"
