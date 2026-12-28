"""Assertions on the build context, the images and the compose file.

None of these surfaces had any gate at all before the 2026-07-30 audit, and
each defect here is invisible to `docker compose config` and to hadolint:

docker-4  `.dockerignore`'s `node_modules/` is ANCHORED to the context root, so
          it excluded a directory that does not exist while frontend/node_modules
          - 207 MB, root-owned on the deploy host - was shipped into every build
          context.
docker-7  `env_file: .env` handed the DB *root* password and the restic
          repository password to the two containers that process untrusted
          uploads. The app ignores them as extra keys; that is not the same as
          them not being there.
docker-10 Redis's `maxmemory` equalled its container `mem_limit`, so memory
          pressure was resolved by the kernel OOM-killing redis-server rather
          than by Redis refusing the write - which is the entire point of
          choosing `noeviction`.
docker-11 the frontend image's own HEALTHCHECK used `localhost`, the exact form
          the compose file documents as broken for this image (busybox wget
          resolves it to ::1; nginx here listens on IPv4 only).
docker-12 the backend runtime image carried gcc and the MariaDB headers, used
          only to build wheels that all ship prebuilt - a C toolchain living in
          the container that handles uploads.

From the 2026-07-30 audit.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def dockerignore() -> list[str]:
    return [
        ln.strip()
        for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]


@pytest.fixture(scope="module")
def compose() -> str:
    return (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


def _backend_cmd() -> str:
    """The shell command the backend image runs. Its CMD is the JSON form of
    `/bin/sh -c "<command>"`, decoded the way Docker reads it: line
    continuations joined first, then the array parsed."""
    dockerfile = (ROOT / "docker" / "backend" / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"^CMD\s+(.+?)(?=\n[A-Z]|\Z)", dockerfile, re.M | re.S)
    assert m, "no CMD in the backend Dockerfile"
    argv = json.loads(m.group(1).replace("\\\n", ""))
    assert argv[:2] == ["/bin/sh", "-c"] and len(argv) == 3, argv
    return argv[2]


# --- docker-4 ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"])
def test_heavy_directories_are_ignored_at_any_depth(dockerignore, name):
    """A bare `foo/` pattern only matches at the context root. Every one of
    these lives in a subdirectory."""
    anchored = f"{name}/"
    globbed = f"**/{name}/"
    assert globbed in dockerignore, (
        f"'{anchored}' only excludes a root-level {name}; the real one is in a "
        f"subdirectory and was copied into every build context"
    )


def test_the_build_context_excludes_the_frontend_build_output(dockerignore):
    """`dist/` is rebuilt inside the image; shipping the host's copy in means
    whatever was last built locally rides along."""
    assert "**/dist/" in dockerignore


# --- docker-12 ---------------------------------------------------------------


def test_the_backend_runtime_image_has_no_compiler():
    dockerfile = (ROOT / "docker" / "backend" / "Dockerfile").read_text(encoding="utf-8")
    installs = re.findall(r"apt-get install[^\n]*(?:\\\n[^\n]*)*", dockerfile)
    joined = " ".join(installs)
    for banned in ("gcc", "g++", "build-essential", "libmariadb-dev"):
        assert banned not in joined, (
            f"{banned} is back in the runtime image; if a dep needs to build "
            "from source the answer is a builder stage, not a compiler in "
            "production"
        )
    # The image installs no OS package any more, so the lines above match
    # nothing: what would bring a compiler in today is the base. The runtime
    # stage is the LAST one and must stay a slim image; the full one that the
    # `deps` stage builds wheels on ships gcc.
    stages = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    assert len(stages) >= 2, f"expected a build stage and a runtime stage, found {stages}"
    assert "-slim" in stages[-1], f"the runtime stage is {stages[-1]}: a non-slim python image carries a compiler"


def test_the_backend_cmd_execs_so_uvicorn_becomes_pid_1():
    """Docker wraps a shell-form CMD as ["/bin/sh","-c", ...]. Without a leading
    `exec` the shell STAYS PID 1 with uvicorn as its child - measured on the
    reference host, PID 1 was `/bin/sh -c uvicorn ...` and uvicorn was PID 22.
    A POSIX shell does not forward signals, so `docker stop` SIGTERM'd the shell,
    uvicorn never heard it, and everything was SIGKILLed once the 10s grace ran
    out: FastAPI's lifespan shutdown and uvicorn's connection drain never ran,
    and `serve_response`'s `download_finished` BackgroundTask never fired,
    leaving stale entries in the transfer_activity ZSET the maintenance drain
    counts before a self-update. Measured: 10s to stop with NO shutdown line
    logged at all, versus 1s and the full sequence once `exec` was added.

    A shell is required because $FORWARDED_ALLOW_IPS must expand (hardcoding
    it was audit 2026-07-30: the documented hardening setting had no reader).
    So the CMD is the JSON form of `/bin/sh -c "exec uvicorn ..."` - what Docker
    itself runs for a shell-form CMD, and what hadolint (DL3025) and BuildKit
    (JSONArgsRecommended) accept. The bare exec-form CMD those linters suggest
    would drop the expansion, which is why the wrapper and the `exec` are pinned.
    """
    body = _backend_cmd()
    assert body.lstrip().startswith("exec "), (
        "backend CMD must start with `exec`, or /bin/sh stays PID 1 and uvicorn never receives SIGTERM"
    )
    assert "${FORWARDED_ALLOW_IPS:-" in body, "the forwarded-allow-ips flag must stay variable-driven"


def test_forwarded_allow_ips_has_one_name_and_one_default():
    """Which peer uvicorn trusts for X-Forwarded-For decides the address every
    rate limit, audit row and scan-guard counter keys on. It is set in four
    places - the image ENV, the image CMD's fallback, the dev compose's
    fallback and the value `.env.example` ships (install.sh copies it) - and
    they drifted: an EMPTY value in .env reached the production CMD as "" (trust
    nobody) while dev read it as `*`. Every fallback must be `:-` (empty counts
    as unset) and all four must agree. No other compose file may set the flag
    or the variable, or one stack would quietly differ from the rest."""
    dockerfile = (ROOT / "docker" / "backend" / "Dockerfile").read_text(encoding="utf-8")
    dev = (ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    env_m = re.search(r'^ENV FORWARDED_ALLOW_IPS="([^"]*)"$', dockerfile, re.M)
    cmd_m = re.search(r'--forwarded-allow-ips="\$\{FORWARDED_ALLOW_IPS:-([^}]*)\}"', _backend_cmd())
    dev_m = re.search(r"--forwarded-allow-ips=\$\{FORWARDED_ALLOW_IPS:-([^}]*)\}", dev)
    example_m = re.search(r"^FORWARDED_ALLOW_IPS=(.*)$", env_example, re.M)
    found = {
        "Dockerfile ENV": env_m,
        "Dockerfile CMD `:-` fallback": cmd_m,
        "docker-compose.dev.yml `:-` fallback": dev_m,
        ".env.example value": example_m,
    }
    missing = [where for where, m in found.items() if m is None]
    assert not missing, f"FORWARDED_ALLOW_IPS not found in the expected form in: {missing}"
    values = {where: m.group(1).strip() for where, m in found.items() if m}
    assert len(set(values.values())) == 1, f"FORWARDED_ALLOW_IPS defaults disagree: {values}"

    others = sorted(p.name for p in ROOT.glob("docker-compose*.yml") if p.name != "docker-compose.dev.yml")
    assert "docker-compose.yml" in others, others
    for name in others:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "forwarded-allow-ips" not in text and "FORWARDED_ALLOW_IPS" not in text, (
            f"{name} sets the forwarded-allow-ips flag or variable; it must come "
            "from .env through the image CMD like everywhere else"
        )


def test_uvicorn_bounds_its_drain_under_every_stop_grace(executor, compose):
    """Unbounded, uvicorn's graceful shutdown waits for every open connection,
    and the SSE streams live 60s by design: the v2.19.0 update's data-layer
    stop took 20s, and one open stream held a stop for 58s (measured against
    the v2.19.0 image). Docker SIGKILLs at its grace, so that drain never
    completed anyway. The bound must stay under Docker's 10s default grace
    (every compose recreate of the backend) and under the updater's own stop
    timeout, or uvicorn is killed before it exits and the flag buys nothing."""
    m = re.search(r"--timeout-graceful-shutdown[ =](\d+)", _backend_cmd())
    assert m, "the backend CMD lost --timeout-graceful-shutdown"
    bound = int(m.group(1))
    backend = re.search(r"\n  backend:\n(.*?)(?=\n  [a-z][a-z-]*:\n)", compose, re.S)
    assert backend, "no backend service in docker-compose.yml"
    assert "stop_grace_period" not in backend.group(1), "a compose grace moves the ceiling; re-derive it"
    assert 0 < bound < 10
    assert bound < executor.APP_STOP_TIMEOUT_SEC
    dev = (ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert re.search(rf'"--timeout-graceful-shutdown",\s*"{bound}"', dev), "dev runs a different bound"


def _backend_healthcheck() -> list[str]:
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    return services["backend"]["healthcheck"]["test"]


def test_the_backend_healthcheck_runs_the_images_own_python():
    """curl was in the backend image for this check alone. The image ships no OS
    package now - one network tool fewer in the container that handles uploads -
    so the check must need nothing the image lacks: its own Python."""
    assert _backend_healthcheck()[:3] == ["CMD", "python", "-c"]


@pytest.fixture
def health_server():
    """A stand-in for /api/health whose answer the test sets."""
    import http.server
    import threading

    state = {"status": 200}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # the stdlib's name
            self.send_response(state["status"] if self.path == "/api/health" else 404)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, state
    server.shutdown()
    server.server_close()


def test_the_backend_healthcheck_fails_on_an_error_and_never_uses_a_proxy(health_server):
    """The compose healthcheck's own snippet, pointed at a stand-in: a 2xx is
    healthy, a 503 and a refused port are not - and an HTTP_PROXY in the
    environment (operators set one in .env for outbound calls) must not route
    the loopback probe, or a proxy outage would mark a healthy backend down."""
    server, state = health_server
    url = "http://127.0.0.1:8000/api/health"
    snippet = _backend_healthcheck()[3]
    assert url in snippet
    env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9",
        "NO_PROXY": "",
        "no_proxy": "",
    }

    def probe(port: int) -> int:
        code = snippet.replace(url, f"http://127.0.0.1:{port}/api/health")
        return subprocess.run(  # noqa: S603 - the compose file's own snippet
            [sys.executable, "-c", code], env=env, capture_output=True, timeout=30
        ).returncode

    port = server.server_port
    assert probe(port) == 0, "a healthy backend reported unhealthy (did the probe use the proxy?)"
    state["status"] = 503
    assert probe(port) != 0, "a 503 passed the healthcheck"
    server.shutdown()
    server.server_close()
    assert probe(port) != 0, "a refused connection passed the healthcheck"


# --- docker-11 ---------------------------------------------------------------


# --- the worker's healthcheck asks its heartbeat, and only an image that has one ---
#
# 2026-12-13: the worker's check pinged Redis from a process of its own, so a
# worker whose arq loop hung stayed "healthy". It now runs the image's
# scripts/worker_health.py (the heartbeat's age) - when the image has it.


def _worker_healthcheck() -> list[str]:
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    return services["worker"]["healthcheck"]["test"]


@pytest.mark.parametrize("image_has_the_script", [True, False])
def test_the_worker_healthcheck_runs_the_heartbeat_script_only_where_the_image_has_it(
    tmp_path: Path, image_has_the_script: bool
) -> None:
    """The compose line itself, run by /bin/sh in a stand-in /app with a stand-in
    `python` that records what it was asked to run.

    A Rollback starts the PREVIOUS release's image against this compose file
    (docs/engineering/self-update.md). An image from before the script writes no
    heartbeat; judged by one that only ages it would read unhealthy for ever,
    so there the line must fall back to the ping it replaced. Either way the
    check's own exit status is the container's health."""
    test = _worker_healthcheck()
    assert test[0] == "CMD-SHELL" and len(test) == 2, test

    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    if image_has_the_script:
        (app / "scripts" / "worker_health.py").write_text("", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "python"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$PYLOG"\nexit "${PYEXIT:-0}"\n', encoding="utf-8")
    stub.chmod(0o755)
    log = tmp_path / "python.log"

    for code in (0, 1):
        env = {"PATH": f"{bindir}:/usr/bin:/bin", "PYLOG": str(log), "PYEXIT": str(code)}
        r = subprocess.run(  # noqa: S603 - this repo's own compose line
            ["/bin/sh", "-c", test[1]], cwd=app, env=env, capture_output=True, text=True, timeout=30
        )
        assert r.returncode == code, r.stdout + r.stderr
        ran = log.read_text(encoding="utf-8").strip()
        if image_has_the_script:
            assert ran == "scripts/worker_health.py", ran
        else:
            assert ran.startswith("-c ") and "ping()" in ran and "worker_health" not in ran, ran


def test_the_worker_healthcheck_allows_for_the_scripts_own_start() -> None:
    """The script imports the app's settings, unlike the bare ping before it."""
    hc = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["worker"]["healthcheck"]
    assert int(hc["timeout"].rstrip("s")) >= 10
    assert (ROOT / "backend" / "scripts" / "worker_health.py").is_file()


def test_the_frontend_image_healthcheck_uses_an_ipv4_literal():
    """busybox wget resolves `localhost` to ::1 first and nginx here listens on
    IPv4 only - which is why the compose healthcheck spells out 127.0.0.1. The
    image's built-in one did not, so it reported unhealthy while serving."""
    dockerfile = (ROOT / "docker" / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    hc = [ln for ln in dockerfile.splitlines() if "healthz" in ln]
    assert hc, "the frontend image has no healthcheck"
    for line in hc:
        assert "127.0.0.1" in line, line
        assert "localhost" not in line, line


def test_the_compose_healthcheck_agrees_with_it(compose):
    """The two used to disagree, which is how one of them stayed wrong."""
    assert "http://127.0.0.1/healthz" in compose


# --- docker-10 ---------------------------------------------------------------


def test_redis_maxmemory_leaves_headroom_under_its_container_limit(compose):
    mem = re.search(r"mem_limit:\s*\$\{REDIS_MEM_LIMIT:-(\d+)m\}", compose)
    maxmem = re.search(r"--maxmemory\s+\$\{REDIS_MAXMEMORY:-(\d+)mb\}", compose)
    assert mem and maxmem, "could not read the two limits"
    limit, cap = int(mem.group(1)), int(maxmem.group(1))
    assert cap < limit, (
        f"maxmemory {cap}mb == container limit {limit}m: pressure is resolved "
        "by the OOM killer, not by Redis refusing the write"
    )
    assert cap <= limit * 0.85, (
        "Redis needs headroom above maxmemory for copy-on-write and client "
        f"buffers; {cap}mb of {limit}m leaves too little"
    )


def test_redis_still_refuses_rather_than_evicting(compose):
    """Control: eviction would silently drop rate-limit buckets and ARQ jobs."""
    assert "--maxmemory-policy noeviction" in compose


# --- docker-7 ----------------------------------------------------------------


_HOST_ONLY_SECRETS = ["DB_ROOT_PASSWORD", "BACKUP_RESTIC_PASSWORD", "BACKUP_RESTIC_REPO"]


@pytest.mark.parametrize("key", _HOST_ONLY_SECRETS)
def test_operator_only_secrets_are_blanked_for_the_app_containers(compose, key):
    """`environment:` wins over `env_file:`, so an explicit empty value is what
    keeps these out of the containers that handle untrusted uploads."""
    # Both app services must blank it; the db service legitimately consumes
    # DB_ROOT_PASSWORD as MYSQL_ROOT_PASSWORD. Read the RESOLVED mapping: since
    # 2026-11-08 both services merge one shared `x-app-environment` block, so a
    # text count would see the value once.
    services = yaml.safe_load(compose)["services"]
    for svc in ("backend", "worker"):
        assert services[svc]["environment"].get(key) == "", f"{key} is not blanked for {svc}"


@pytest.mark.parametrize("dotenv", [{}, {"TUS_HOOK_ALLOWED_IPS": ""}])
def test_only_tusd_may_call_the_hook_route_unless_the_operator_says_otherwise(compose, dotenv):
    """TUS_HOOK_ALLOWED_IPS was an opt-in every operator had to set by hand - and
    the docs once recommended tusd's ADDRESS, which an update's recreate
    changes. compose defaults it to the service that sends the hooks; .env.example
    ships the line empty, which means the default too."""
    services = yaml.safe_load(compose)["services"]
    assert "-hooks-http=http://backend:8000/api/internal/tus-hooks" in services["tusd"]["command"]
    for svc in ("backend", "worker"):
        raw = services[svc]["environment"]["TUS_HOOK_ALLOWED_IPS"]
        assert _interpolate(raw, dotenv) == "tusd", svc
        assert _interpolate(raw, {"TUS_HOOK_ALLOWED_IPS": "10.0.0.5"}) == "10.0.0.5", svc
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^TUS_HOOK_ALLOWED_IPS=$", env_example, re.M), "the example sets a value of its own again"


def test_the_database_still_gets_its_root_password(compose):
    """Control: blanking these must not break the one service that needs one."""
    assert "MYSQL_ROOT_PASSWORD: ${DB_ROOT_PASSWORD:?" in compose


# --- audit #2: the restore drill copies files that must still exist ---------


def test_the_restore_drill_only_copies_files_that_exist():
    """The drill has now silently rotted twice.

    It copied `docker/mariadb/init.sql`, which was renamed to `init.sh` on
    2026-07-30. `set -e` killed the run on the next Sunday tick and every one
    after; the systemd unit failed with no alert and
    `backups/LAST_SUCCESSFUL_DRILL` kept showing an old timestamp, so the first
    real end-to-end exercise of scripts/restore.sh would have happened during an
    incident.

    Reading the paths out of the script - rather than asserting one filename -
    is what makes this catch the NEXT rename too.
    """
    root = ROOT
    drill = (root / "scripts" / "restore_drill_e2e.sh").read_text()
    missing = []
    for src in re.findall(r'cp[^\n]*"\$ROOT/([^"]+)"', drill):
        if "$" in src:  # a variable path - not resolvable here
            continue
        if not (root / src).exists():
            missing.append(src)
    assert missing == [], f"the drill copies files that no longer exist: {missing}"


def test_the_drill_copies_the_db_init_file_compose_actually_mounts():
    """Tied to the mount, so a rename has to break this test rather than the
    Sunday timer."""
    compose = (ROOT / "docker-compose.yml").read_text()
    m = re.search(r"docker/mariadb/(\S+?):/docker-entrypoint-initdb\.d/", compose)
    assert m, "compose no longer mounts a mariadb init file - update this test"
    mounted = m.group(1)
    drill = (ROOT / "scripts" / "restore_drill_e2e.sh").read_text()
    assert f"docker/mariadb/{mounted}" in drill, (
        f"compose mounts docker/mariadb/{mounted} and the drill copies something else"
    )


def test_tusd_never_serves_an_upload_back(compose):
    """tusd's download endpoint is on by default: GET /uploads/<id> streams the
    bytes received so far to anyone holding the URL - unscanned, unapproved,
    unlogged, and from the company's domain (B2-01). No client of this product
    reads a tus URL back; a finished upload is served by the backend only."""
    command = yaml.safe_load(compose)["services"]["tusd"]["command"]
    assert "-disable-download" in command
    assert "-hooks-http=http://backend:8000/api/internal/tus-hooks" in command, "vacuity guard: not tusd's argv"


def test_every_infra_image_is_pinned_by_digest(compose):
    """A tag on Docker Hub is re-pointed at rebuilds, and a tag-only pin follows
    them silently (the reference host ran older builds of three of these four
    tags on 2026-10-30 without anything saying so). `tag@sha256:` makes each
    rebuild a commit and lets the updater recreate the service when, and
    only when, the running image is not the pinned one. Generic over the four
    services, so a future bump that drops the digest fails here."""
    services = yaml.safe_load(compose)["services"]
    for name in ("db", "redis", "clamav", "tusd"):
        image = services[name]["image"]
        assert re.fullmatch(r"[a-z0-9./-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}", image), f"{name}: {image}"


# --- the capability policy (2026-10-30) --------------------------------------
#
# Every service drops ALL capabilities and adds back the measured minimum of its
# image's root phase; the sets below ARE the policy (they duplicate the compose
# file on purpose, like the step-up list - a new capability is a deliberate,
# documented change, not a bump that happens). Measured from the pinned images'
# entrypoints and the live containers' modes; the reasons sit beside each
# capability in docker-compose.yml.

_CAPABILITY_SETS = {
    "db": ["CHOWN", "DAC_READ_SEARCH", "SETGID", "SETUID"],
    # KILL: the image's tini stays PID 1 as root and must forward `docker stop`'s
    # SIGTERM to the uid-999 server; without it tini exits on EPERM and the
    # server is SIGKILLed before its shutdown save (measured 2026-12-06).
    "redis": ["CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID"],
    "backend": [],
    "worker": [],
    "tusd": [],
    "clamav": ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"],
    "frontend": ["CHOWN", "NET_BIND_SERVICE", "SETGID", "SETUID"],
    "updater-shim": ["DAC_OVERRIDE"],
}
_NEVER = {"ALL", "SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE", "SYS_RAWIO", "NET_ADMIN", "DAC_OVERRIDE"}


def test_every_service_drops_all_capabilities(compose):
    """Generic over the services, so a new one cannot ship with Docker's default
    fourteen capabilities by omission."""
    services = yaml.safe_load(compose)["services"]
    for name, svc in services.items():
        assert svc.get("cap_drop") == ["ALL"], f"{name} keeps Docker's default capability set"
        assert "privileged" not in svc, name
        added = set(svc.get("cap_add") or [])
        # DAC_OVERRIDE: the shim writes the uid-1000 state dir; clamd and
        # freshclam open their log files in the clamav-owned /var/log/clamav as
        # root before dropping (measured: without it clamd never starts).
        allowed_override = {"DAC_OVERRIDE"} if name in ("updater-shim", "clamav") else set()
        assert not (added & _NEVER) - allowed_override, f"{name} adds back {sorted(added & _NEVER)}"


def test_the_capability_sets_are_the_measured_minimum(compose):
    services = yaml.safe_load(compose)["services"]
    assert set(services) == set(_CAPABILITY_SETS), "a new service needs a measured cap_add here"
    for name, expected in _CAPABILITY_SETS.items():
        actual = sorted(services[name].get("cap_add") or [])
        assert actual == sorted(expected), f"{name}: {actual} != {sorted(expected)}"
        if not expected:
            assert "cap_add" not in services[name], f"{name} never runs as root; nothing to add back"


def test_no_override_file_widens_the_capability_policy():
    """The dev, e2e and docs compose files layer on docker-compose.yml and must
    inherit the policy, not redefine it (the dev file carries compose's
    `!override` tag, which PyYAML cannot load, hence a text scan)."""
    for name in ("docker-compose.dev.yml", "docker-compose.e2e.yml", "docker-compose.docs.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for key in ("cap_add", "cap_drop", "privileged"):
            assert key not in text, f"{name} sets {key}"
        assert not re.search(r"^\s+user:", text, re.M), f"{name} sets a user"


def test_compose_has_no_development_fallback_for_the_environment():
    """`ENVIRONMENT: ${ENVIRONMENT:-development}` on backend and worker meant a
    .env without the key - an old hand-kept one, or a copy of the example with
    the line dropped - ran a public instance in development mode: dev seeding,
    /docs exposed, insecure cookies and token-bearing mail bodies in the
    container log. Only `install.sh` flipped it, and only on a fresh .env.
    Compose must refuse instead (`:?`), the same way it refuses a missing
    `FH_TAG`, and the example must ship production (audit 2026-11-08)."""
    import yaml

    compose_text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    compose = yaml.safe_load(compose_text)
    for svc in ("backend", "worker"):
        value = compose["services"][svc]["environment"]["ENVIRONMENT"]
        assert value.startswith("${ENVIRONMENT:?"), f"{svc}: ENVIRONMENT has a fallback again: {value}"
    lines = [ln for ln in compose_text.splitlines() if ln.strip().startswith("ENVIRONMENT:")]
    assert len(lines) == 1, lines  # one definition, in the shared x-app-environment anchor
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    m = re.search(r"^ENVIRONMENT=(.*)$", env_example, re.M)
    assert m is not None and m.group(1).strip() == "production", (
        f".env.example ships ENVIRONMENT={m.group(1) if m else None!r}; it must be production"
    )
    # The local stacks say development themselves, so they still come up.
    for override in ("docker-compose.dev.yml", "docker-compose.e2e.yml"):
        text = (ROOT / override).read_text(encoding="utf-8")
        assert text.count("ENVIRONMENT: development") == 2, override


def test_scripts_pull_the_alpine_the_shim_is_built_on():
    """The host scripts ran a bare `alpine` for their chown/rm helpers - the one
    image in the repo outside every pin (audit 2026-11-08). They now name the
    tag the updater-shim Dockerfile is built FROM, which `fleet images`
    watches, and this keeps the two in lockstep."""
    shim = (ROOT / "docker" / "updater-shim" / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"^FROM (alpine:\S+)", shim, re.M)
    assert m, "the shim is no longer built FROM alpine - pick another reference"
    pinned = m.group(1).split("@")[0]
    sources = [ROOT / "install.sh", *(ROOT / "scripts").glob("*.sh"), *(ROOT / "scripts" / "lib").glob("*.sh")]
    runs = [
        (p.name, line.strip())
        for p in sources
        for line in p.read_text(encoding="utf-8").splitlines()
        if "docker run" in line and re.search(r"\salpine[:\s]|\salpine$", line)
    ]
    assert runs, "vacuity guard: no `docker run ... alpine` found"
    stray = [f"{name}: {line[:100]}" for name, line in runs if f" {pinned} " not in f"{line} "]
    assert not stray, f"`docker run` of an alpine other than {pinned}: {stray}"


# --- I1-04: the app images follow GHCR_OWNER ---------------------------------


def _interpolate(value: str, env: dict[str, str]) -> str:
    """compose's `${VAR:-default}` and `${VAR:?error}`, the two forms used here."""

    def sub(m: re.Match) -> str:
        name, op, arg = m.groups()
        if env.get(name):
            return env[name]
        assert op == ":-", f"{name} is required"
        return arg

    return re.sub(r"\$\{(\w+)(:-|:\?)([^}]*)\}", sub, value)


@pytest.mark.parametrize("owner", [None, "acme"])
def test_the_app_images_follow_ghcr_owner_as_the_updater_and_the_scripts_do(compose, owner):
    """A fork sets GHCR_OWNER, as the operator guide says. The executor verifies
    and tags ghcr.io/<GHCR_OWNER>/fileheron-<img>:<tag> and the shim verifies its
    executor there, but compose named ghcr.io/phoen-ix literally: its `up` then
    pulled and ran UPSTREAM's images, unverified, or failed into a rollback."""
    env = {"FH_TAG": "v2.37.0", **({"GHCR_OWNER": owner} if owner else {})}
    run_py = (ROOT / "docker" / "updater-executor" / "run.py").read_text(encoding="utf-8")
    default = re.search(r'^GHCR_OWNER = os\.environ\.get\("GHCR_OWNER", "([^"]+)"\)$', run_py, re.M)
    assert default, "run.py no longer reads GHCR_OWNER with a default"
    want = owner or default.group(1)
    services = yaml.safe_load(compose)["services"]
    assert _interpolate(services["updater-shim"]["environment"]["GHCR_OWNER"], env) == want
    for svc in ("backend", "worker", "frontend", "updater-shim"):
        assert _interpolate(services[svc]["image"], env) == f"ghcr.io/{want}/fileheron-{svc}:v2.37.0", svc
        script = subprocess.run(  # noqa: S603 - this repository's own script
            ["bash", "-c", f". scripts/lib/release-common.sh && service_image {svc}"],  # noqa: S607
            cwd=ROOT,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **({"GHCR_OWNER": owner} if owner else {})},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert script.stdout == f"ghcr.io/{want}/fileheron-{svc}", script.stderr


# --- I1-15: images named outside their pins -----------------------------------
#
# restore.sh and the drill ran Valkey by a tag written beside compose's digest
# pin, and the Makefile's typecheck/lint-docker floated `python:3.15-*` after CI
# had moved to 3.15.2: a pin bump edited one place and left the copies behind.
# Every valkey, mariadb and python image the scripts, the Makefile and the
# workflows name must be a pin: compose's for valkey and mariadb, a Dockerfile's
# FROM for python. A digest, where one is written, must be the pin's too.

_IMAGE_REF = re.compile(r"(?<![\w./-])((?:valkey/valkey|mariadb|python):[A-Za-z0-9][\w.-]*(?:@sha256:[0-9a-f]{64})?)")


def _image_pins(compose_text: str) -> dict[str, set[str]]:
    services = yaml.safe_load(compose_text)["services"]
    froms = {
        m.group(1)
        for dockerfile in (ROOT / "docker").glob("*/Dockerfile")
        for m in re.finditer(r"^FROM (python:\S+)", dockerfile.read_text(encoding="utf-8"), re.M)
    }
    return {
        "valkey/valkey": {services["redis"]["image"]},
        "mariadb": {services["db"]["image"]},
        "python": froms,
    }


def _named_images() -> list[tuple[str, str]]:
    sources = [
        *(ROOT / "scripts").glob("*.sh"),
        *(ROOT / "scripts" / "lib").glob("*.sh"),
        ROOT / "Makefile",
        *(ROOT / ".github" / "workflows").glob("*.yml"),
    ]
    return [
        (f"{path.relative_to(ROOT)}:{n}", m.group(1))
        for path in sources
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if not line.lstrip().startswith("#")
        for m in _IMAGE_REF.finditer(line)
    ]


def _off_pin(ref: str, pins: dict[str, set[str]]) -> bool:
    repo = ref.split(":", 1)[0]
    if "@" in ref:
        return ref not in pins[repo]
    return ref not in {pin.split("@", 1)[0] for pin in pins[repo]}


def test_every_valkey_mariadb_and_python_image_named_is_a_pin(compose):
    pins = _image_pins(compose)
    assert all(pins.values()), f"vacuity guard: a pin went missing: {pins}"
    named = _named_images()
    assert {ref.split(":", 1)[0] for _where, ref in named} >= {"mariadb", "python"}, named
    stray = [f"{where}: {ref}" for where, ref in named if _off_pin(ref, pins)]
    assert not stray, f"an image outside its pin: {stray}; pins: {pins}"


def test_the_pin_scan_sees_a_floating_tag_and_a_foreign_digest(compose):
    pins = _image_pins(compose)
    redis = next(iter(pins["valkey/valkey"]))
    assert not _off_pin(redis, pins) and not _off_pin(redis.split("@")[0], pins)
    assert _off_pin("python:3.15-slim", pins)
    assert _off_pin(redis.split("@")[0] + "@sha256:" + "0" * 64, pins)
    assert [m.group(1) for m in _IMAGE_REF.finditer("x python:3.15-trixie sh -c 'mariadb:11'")] == [
        "python:3.15-trixie",
        "mariadb:11",
    ]
