# Developer convenience targets. `make lint` / `make test` mirror the CI gates;
# the up/dev/down/build/seed helpers wrap the common docker compose + npm
# commands. See CONTRIBUTING.md. Heavy release work stays in the release
# workflow, not here.

.DEFAULT_GOAL := help

# Single-source the ruff pin from backend/pyproject.toml so this Makefile can
# never drift from CI. Bump it there; lint-backend then tells every dev to
# resync their local ruff.
RUFF_PIN := $(shell sed -n 's/.*"ruff==\([0-9.]*\)".*/\1/p' backend/pyproject.toml)

.PHONY: help lint lint-backend lint-frontend lint-docker typecheck test test-backend \
	test-frontend test-mariadb up dev dev-down dev-project dev-data down build seed fmt

# The dev stack is a compose project of its own. docker-compose.yml (`name:`) and
# .env.example both name the LIVE project `fileheron`, so the dev overlay without
# a name recreated a running production stack as the dev one - development mode,
# insecure cookies, the source with --reload, db and Valkey published - and
# Ctrl-C stopped it. COMPOSE_PROJECT_NAME on the command beats both; the overlay
# gives every service it builds an image name of its own. COMPOSE_HOST_ROOT is
# the root of every data mount: pinned here to this checkout, as the e2e and docs
# stacks unset it, so no environment or .env points the dev stack at another data/.
DEV_PROJECT := fileheron_dev
DEV_COMPOSE := COMPOSE_PROJECT_NAME=$(DEV_PROJECT) COMPOSE_HOST_ROOT="$(CURDIR)" docker compose -f docker-compose.yml -f docker-compose.dev.yml

help:
	@echo "Targets:"
	@echo "  lint / lint-backend / lint-frontend   CI lint gates (ruff check + format, eslint, prettier)"
	@echo "  lint-docker    backend ruff in an ephemeral python:3.15.2-slim-trixie (no local ruff needed)"
	@echo "  typecheck      backend mypy, exactly as CI's infra-lint job runs it"
	@echo "  test / test-backend / test-frontend   pytest (needs backend requirements-dev.lock) + vitest"
	@echo "  test-mariadb   the three real-MariaDB test files, in throwaway containers"
	@echo "  build          frontend production build (vue-tsc type-check + vite)"
	@echo "  dev / dev-down the docker compose dev stack, project fileheron_dev (auto-reload + HMR)"
	@echo "  up / down      start / stop the compose stack"
	@echo "  seed           seed the dev test accounts into the running dev stack"
	@echo "  fmt            autoformat the frontend (prettier)"

lint: lint-backend lint-frontend typecheck

test: test-backend test-frontend

# Assumes `cd backend && pip install --require-hashes --no-deps -r requirements-dev.lock`
# (see CONTRIBUTING.md). In-memory SQLite via conftest - no running services needed.
test-backend:
	cd backend && python -m pytest -q --cov=app --cov-report=

test-frontend:
	cd frontend && npm run test

# The three RUN_ALEMBIC_ROUNDTRIP files, which skip in `make test-backend`
# because they need a real MariaDB. CI runs them as an Actions `service:`
# container; this is the local equivalent, and it exists because there was no
# supported local path at all - so every session hand-rolled
# `docker run -d --name … mariadb:11`, without --rm, and stranded a ~167 MB
# anonymous volume each time. The script cleans up after itself; see its header.
test-mariadb:
	scripts/run_mariadb_tests.sh

build:
	cd frontend && npm run build

dev: dev-project dev-data
	$(DEV_COMPOSE) up

dev-down: dev-project
	$(DEV_COMPOSE) down

up:
	docker compose up -d

down:
	docker compose down

seed: dev-project
	$(DEV_COMPOSE) exec backend python scripts/seed_dev.py

# Like scripts/lib/throwaway-stack.sh for the e2e and docs stacks: never a name
# that could be a checkout's live stack.
dev-project:
	@case "$(DEV_PROJECT)" in *_dev) ;; *) echo "make: refusing the dev stack as project '$(DEV_PROJECT)' (must end in _dev; fileheron is the live stack)" >&2; exit 1 ;; esac

# The project name keeps the dev stack off another stack's containers, not off
# its data: in the live checkout - or one an e2e run is using - `make dev` ran a
# second Valkey on that AOF and a second root shim on its /state and /private,
# whose startup sweep fails an in-flight update. So no running container of
# another project may bind-mount this checkout's data/ (only `dev` starts
# anything; dev-down and seed need no such check).
dev-data:
	@ids=$$(docker ps -q) || { echo "make: cannot list the running containers" >&2; exit 1; }; \
	[ -n "$$ids" ] || exit 0; \
	held=$$(docker inspect --format '{{$$p := index .Config.Labels "com.docker.compose.project"}}{{$$n := .Name}}{{range .Mounts}}{{$$p}}|{{$$n}}|{{.Source}}{{println}}{{end}}' $$ids \
		| awk -F'|' -v data='$(CURDIR)/data' -v dev='$(DEV_PROJECT)' \
			'$$1 != dev && ($$3 == data || index($$3, data "/") == 1) { print "  " substr($$2, 2) " (project " ($$1 == "" ? "none" : $$1) "): " $$3 }'); \
	[ -z "$$held" ] || { printf "make: refusing the dev stack - running containers use this checkout's data/; run it from a separate clone:\n%s\n" "$$held" >&2; exit 1; }

# mypy runs in CI's infra-lint job, and used to be invisible here - it was
# absent from this file and from CONTRIBUTING's gate table, so the documented
# local gate was ruff-only and a type error first surfaced on a red main. Runs
# in an ephemeral container matching the backend image (the full Debian one: on
# 3.15 hiredis and PyYAML build from source), so it needs nothing
# installed on the host and cannot drift from the pinned mypy in pyproject.
# `app scripts` is the same scope CI uses.
typecheck:
	cd backend && docker run --rm -v "$$PWD":/w -w /w -e PYTHONDONTWRITEBYTECODE=1 \
		-e PIP_ROOT_USER_ACTION=ignore python:3.15.2-trixie sh -c \
		'set -e; pip install -q --require-hashes --no-deps -r requirements-dev.lock; \
		 python -m mypy app scripts'

# Frontend uses prettier; backend style is enforced by ruff (make lint).
fmt:
	cd frontend && npm run format

# Runs the same ruff CI runs. Guards the drift that reddened v1.60.0/v1.61.0:
# if the local ruff is not the pinned version it fails loudly with the one
# command that fixes it, instead of silently linting with the wrong ruff (or,
# on a too-old ruff, failing to even parse the config). --no-cache avoids a
# root-owned .ruff_cache/ in the repo dir.
lint-backend:
	@have=$$(cd backend && ruff --version 2>/dev/null | awk '{print $$2}'); \
	if [ "$$have" != "$(RUFF_PIN)" ]; then \
		echo "local ruff '$$have' != pinned '$(RUFF_PIN)'"; \
		echo "  fix: pip install --user --upgrade ruff==$(RUFF_PIN)   (or: make lint-docker)"; \
		exit 1; \
	fi; \
	cd backend && ruff check --no-cache . && ruff format --check --no-cache .

lint-frontend:
	cd frontend && npm run lint && npm run format:check

# Escape hatch when the host ruff can't/shouldn't be synced: re-resolves the
# pin in a throwaway container, faithful to CI with nothing installed on the
# host. --no-cache keeps it from leaving a root-owned .ruff_cache behind.
lint-docker:
	cd backend && docker run --rm -v "$$PWD":/w -w /w -e PIP_ROOT_USER_ACTION=ignore python:3.15.2-slim-trixie \
		sh -c "pip install -q ruff==$(RUFF_PIN) && ruff check --no-cache . && ruff format --check --no-cache ."
