"""Container lifecycle in the shipped scripts and workflows.

A `docker run -d` without `--rm`, torn down later with a `docker rm -f` that
has no `-v`, strands the image's anonymous volumes forever. For `mariadb:11`
(`VOLUME /var/lib/mysql`) and `redis:7-alpine` (`VOLUME /data`) that is ~167 MB
and ~a dataset per invocation.

That is not hypothetical here. On 2026-08-23 the reference host was found
accumulating ~1 GB/day of stranded MariaDB datadirs. The generator was not a
scheduled job and not any script in this repo - it was a `docker run -d --name
… mariadb:11` typed by hand, once per session, because the three
`RUN_ALEMBIC_ROUNDTRIP` files need a real database and **the repo offered no
supported local way to get one**. Their docstrings said "point ``DB_*`` at a
throwaway MariaDB" and stopped there, so the throwaway was re-invented every
time, and the re-invented one leaked. `scripts/run_mariadb_tests.sh` is the
supported path; this file is what stops the next one drifting back.

The same survey found the identical shape twice more, which is why the scans
below are generic rather than a list of the three sites known today:

* `server-release.yml`'s boot-smoke removed its containers without `-v` and
  never removed the network it created at all - free on an ephemeral GitHub
  runner, the same ~1 GB/day on a self-hosted one.
* `CONTRIBUTING.md`'s e2e recipe omitted `COMPOSE_PROJECT_NAME`, so run verbatim
  from a `fileHeron/` checkout it recreated the LIVE compose project with
  `AV_SKIP=true` and seeded accounts.

Each scan asserts it matched something. A structural test whose pattern has
quietly stopped matching passes forever and pins nothing - the failure this
repo already recorded for `test_wrong_secret_routes.py`, whose first version
sliced a file backwards and examined an empty string.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPTS = _ROOT / "scripts"
_WORKFLOWS = _ROOT / ".github" / "workflows"

# Images that declare a VOLUME, so a container of one that is removed without
# -v leaves an anonymous volume behind.
_VOLUME_IMAGES = ("mariadb", "redis", "postgres", "mysql")


def _shell_sources() -> list[Path]:
    return sorted(list(_SCRIPTS.rglob("*.sh")) + list(_WORKFLOWS.glob("*.yml")))


def _detached_runs(text: str) -> list[str]:
    """Every `docker run -d …` invocation, flattened onto one line each."""
    joined = re.sub(r"\\\s*\n\s*", " ", text)
    return [m.group(0) for m in re.finditer(r"docker run\b[^\n]*?\s-d\b[^\n]*", joined)]


def test_the_scan_finds_the_detached_runs_it_is_meant_to_police() -> None:
    """Vacuity guard: if this hits zero, every assertion below is free."""
    found = [(p, r) for p in _shell_sources() for r in _detached_runs(p.read_text())]
    assert len(found) >= 3, f"the `docker run -d` scan matched {len(found)} sites"


@pytest.mark.parametrize("path", _shell_sources(), ids=lambda p: p.name)
def test_a_detached_container_is_either_self_removing_or_removed_with_v(
    path: Path,
) -> None:
    text = path.read_text()
    offenders = []
    for run in _detached_runs(text):
        if " --rm" in run:
            continue
        # No --rm: the teardown must then carry -v, or the anonymous volume of
        # any VOLUME-declaring image outlives the container.
        if re.search(r"docker rm\s+(-[a-zA-Z]*\s+)*-[a-zA-Z]*v", text):
            continue
        if not any(img in run for img in _VOLUME_IMAGES):
            continue
        offenders.append(run.strip()[:120])
    assert not offenders, (
        f"{path.relative_to(_ROOT)}: detached container of a VOLUME-declaring image "
        f"with neither --rm nor a `docker rm -v` teardown:\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize("path", _shell_sources(), ids=lambda p: p.name)
def test_every_created_network_is_removed_again(path: Path) -> None:
    text = path.read_text()
    created = set(re.findall(r"docker network create\s+(?:-[^\s]+\s+)*([\w\"$\{\}-]+)", text))
    if not created:
        pytest.skip("creates no networks")
    for name in created:
        assert re.search(rf"docker network rm\s+{re.escape(name)}", text), (
            f"{path.relative_to(_ROOT)}: creates network {name} and never removes it"
        )


def test_the_local_mariadb_runner_exists_and_cleans_up() -> None:
    """The supported path the test docstrings now point at.

    Both mechanisms are required and neither is redundant: `--rm` covers the
    normal exit but not a killed container or a daemon restart, and the trap's
    `docker rm -f -v` is the only thing that takes the datadir with it.
    """
    runner = _SCRIPTS / "run_mariadb_tests.sh"
    assert runner.exists(), "scripts/run_mariadb_tests.sh is gone; make test-mariadb is broken"
    text = runner.read_text()
    assert "docker run -d --rm" in text
    assert "docker rm -f -v" in text
    assert re.search(r"^trap teardown EXIT$", text, re.M), "teardown is not trapped"
    assert "docker network rm" in text
    # Readiness, not a sleep: the drill's PING-loop defect, one service over.
    assert "innodb_initialized" in text, "readiness must be mariadb's own healthcheck"


def test_the_makefile_target_points_at_the_runner() -> None:
    makefile = (_ROOT / "Makefile").read_text()
    assert "test-mariadb:" in makefile
    assert "scripts/run_mariadb_tests.sh" in makefile


def test_restore_and_the_drill_agree_on_redis_readiness() -> None:
    """v2.13.1 fixed three redis defects in the drill and not in restore.sh.

    The drill is a control; `restore.sh` is the path an operator actually runs
    in an emergency. Hardening only the copy that is exercised weekly is how
    the real one stayed broken - the same "applied to the surfaces someone
    thought of" shape this repo recorded for the recipient-roster rule.
    """
    restore = (_SCRIPTS / "restore.sh").read_text()
    drill = (_SCRIPTS / "restore_drill_e2e.sh").read_text()
    for name, text in (("restore.sh", restore), ("restore_drill_e2e.sh", drill)):
        assert "aof_rewrite_in_progress" in text, (
            f"{name}: waits on aof_last_bgrewrite_status alone, which reads `ok` "
            "before any rewrite has run and cannot observe the one it names"
        )
        assert re.search(r"redis-cli DBSIZE", text), f"{name}: no DBSIZE readiness poll"
        assert "CONFIG SET appendonly yes" in text
        assert "redis-cli CONFIG SET appendonly yes > /dev/null" not in text, (
            f"{name}: discards CONFIG SET's reply - redis-cli exits 0 on an error reply"
        )
    assert "trap loader_down EXIT" in restore, (
        "restore.sh: the redis loader holds ./data/redis and `set -e` can abort "
        "between start and shutdown, stranding it mid-restore"
    )


def test_the_drill_waits_for_mariadbs_own_healthcheck_not_a_bare_select() -> None:
    """The drill builds a FRESH datadir every run, so mariadb's entrypoint first
    runs a TEMPORARY initialisation server that accepts connections and is then
    shut down before the real one starts.

    A gate that breaks out of its retry loop on the first successful `SELECT 1`
    can break against THAT server and find the socket gone one line later. That
    is how the 2026-09-13 drill failed two seconds into a 120s budget with
    "throwaway db never came up", while the identical script passed on
    2026-09-06 - the race is timing-dependent, so one green run proves nothing.
    Same failure family as the redis PING-loop defect above: a probe that passes
    against a server that is not the one you are about to use.
    `run_mariadb_tests.sh` already waits on `innodb_initialized` (pinned by
    test_the_mariadb_runner_cleans_up_after_itself); this keeps the two in step.
    """
    drill = (_SCRIPTS / "restore_drill_e2e.sh").read_text()
    # restore.sh too (I1-10): the documented "MariaDB cannot read its datadir"
    # recovery runs it onto a FRESH datadir, the drill's situation exactly.
    for name in ("restore_drill_e2e.sh", "restore.sh"):
        text = (_SCRIPTS / name).read_text()
        assert "healthcheck.sh --connect --innodb_initialized" in text, (
            f"{name}: db readiness must be mariadb's own healthcheck, not a bare SELECT"
        )
        assert '"SELECT 1"' not in text, (
            f"{name}: a SELECT 1 readiness probe again - it can answer from the init server, which is then shut down"
        )
    assert re.search(r'\[ "\$db_ready" = "1" \] \|\| fail', drill), (
        "the drill must fail only once the retry budget is exhausted, never on a "
        "single un-retried re-test after the loop"
    )


def test_contributing_e2e_recipe_cannot_recreate_the_live_stack() -> None:
    """Compose defaults its project name to the directory - i.e. `fileheron`.

    Without COMPOSE_PROJECT_NAME the documented e2e command recreates the
    running production containers with AV_SKIP=true, ENVIRONMENT=development,
    COOKIE_SECURE=false and two seeded accounts with published credentials.
    """
    text = (_ROOT / "CONTRIBUTING.md").read_text()
    block = re.search(r"### End-to-end.*?(?=\n## )", text, re.S)
    assert block, "the e2e section of CONTRIBUTING.md moved; re-point this test"
    body = block.group(0)
    assert "docker-compose.e2e.yml" in body, "vacuity guard: matched the wrong block"
    assert "COMPOSE_PROJECT_NAME" in body, (
        "CONTRIBUTING's e2e recipe omits COMPOSE_PROJECT_NAME, so run verbatim it "
        "recreates the live compose project with the e2e overrides"
    )
    # Without a teardown line the obvious next step is a bare `docker compose
    # down`, which - for the same reason - stops production.
    assert re.search(r"down\s+-v", body), (
        "CONTRIBUTING's e2e section gives no teardown, so the natural follow-up "
        "is a bare `docker compose down` against whatever project is default"
    )


# --- I1-05: the e2e gate runs the images being released -----------------------


def test_the_e2e_stack_builds_every_image_this_repository_publishes() -> None:
    """The e2e stack is the one place the compose capability policy is exercised
    (E2E_FULL_STACK in CI), but it ran the last PROMOTED updater shim, pulled as
    :latest - never the one being released. A shim that cannot run under the
    policy (read-only rootfs, cap_drop ALL, pids_limit) passed the gate, and on
    each host the update recreates the shim last with no health wait, so every
    later Update and Rollback silently stopped working there."""
    import yaml

    base = yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    e2e = yaml.safe_load((_ROOT / "docker-compose.e2e.yml").read_text(encoding="utf-8"))["services"]
    # Built per release. tusd's image is ours too, but pinned by digest: the stack runs the very image that ships.
    ours = sorted(
        name for name, svc in base.items() if "/fileheron-" in svc["image"] and "@sha256:" not in svc["image"]
    )
    assert ours == ["backend", "frontend", "updater-shim", "worker"], ours
    for name in ours:
        svc = e2e.get(name) or {}
        assert (svc.get("build") or {}).get("context") == ".", f"the e2e stack pulls {name} instead of building it"
        assert svc.get("image", "").startswith(f"fileheron-{name}:${{E2E_IMAGE_TAG"), (name, svc.get("image"))

    script = (_SCRIPTS / "e2e.sh").read_text(encoding="utf-8")
    ups = re.findall(r"^\s*(?:\[.*\] && )?compose up\b.*$", script, re.M)
    assert any("updater-shim" in up for up in ups), "vacuity guard: e2e.sh no longer starts the shim"
    for up in ups:
        assert "--build" in up, f"an `up` that may start a stale image: {up.strip()}"

    run = next(
        step["run"]
        for step in yaml.safe_load((_WORKFLOWS / "e2e.yml").read_text(encoding="utf-8"))["jobs"]["playwright"]["steps"]
        if step.get("name") == "Build the images"
    )
    built = set(re.search(r"docker-compose\.e2e\.yml build ([\w -]+)", run).group(1).split())
    pulled = set(re.search(r"docker-compose\.e2e\.yml pull ([\w -]+)", run).group(1).split())
    assert set(ours) <= built and not set(ours) & pulled, (built, pulled)


# --- I1-02: the dev stack is a project of its own ----------------------------
#
# `make dev` ran `docker compose -f docker-compose.yml -f docker-compose.dev.yml
# up` with no project name, and docker-compose.yml (`name:`) and .env.example
# both name the LIVE project `fileheron`. On a host running it, the dev stack
# replaced production - development mode, insecure cookies, the checkout's
# source with --reload, the database and Valkey published - and Ctrl-C stopped
# it. With `build:` and no image name of its own, the dev overlay also ran (or
# overwrote) the local release images.


def _make(tmp_path: Path, *args: str, running: tuple[tuple[str, str, str], ...] = ()):
    """The real Makefile against a fake docker that logs each call as
    `<project>|<host root>|<args>`. `running`: (project, container, mount source)
    rows the daemon reports - one per bind mount, as `docker inspect` prints
    them for the Makefile's template."""
    import os
    import shutil
    import subprocess

    assert shutil.which("make"), "these tests run the Makefile itself"
    fake = tmp_path / "bin"
    fake.mkdir()
    log = tmp_path / "docker.log"
    mounts = tmp_path / "mounts"
    mounts.write_text("".join(f"{project}|/{name}|{source}\n" for project, name, source in running))
    (fake / "docker").write_text(
        "#!/bin/sh\n"
        f'printf \'%s|%s|%s\\n\' "$COMPOSE_PROJECT_NAME" "$COMPOSE_HOST_ROOT" "$*" >> "{log}"\n'
        f'case "$1" in ps) [ -s "{mounts}" ] && echo c1 ;; inspect) cat "{mounts}" ;; esac\n'
        "exit 0\n"
    )
    (fake / "docker").chmod(0o755)
    # A shell that sourced .env: the live project's name is in the environment,
    # and a host root that is not this checkout.
    env = {
        "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "COMPOSE_PROJECT_NAME": "fileheron",
        "COMPOSE_HOST_ROOT": "/opt/fileHeron",
    }
    # S603/S607: make running this repository's own Makefile against a fake docker.
    r = subprocess.run(  # noqa: S603
        ["make", "-s", "-C", str(_ROOT), *args],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return r, log.read_text().splitlines() if log.exists() else []


_DEV = "compose -f docker-compose.yml -f docker-compose.dev.yml"


@pytest.mark.parametrize(
    ("target", "call"),
    [
        ("dev", f"{_DEV} up"),
        ("dev-down", f"{_DEV} down"),
        ("seed", f"{_DEV} exec backend python scripts/seed_dev.py"),
    ],
)
def test_the_dev_targets_run_as_the_dev_project(tmp_path: Path, target: str, call: str) -> None:
    """On this checkout's data/ too: every data mount is <host root>/data/..."""
    r, calls = _make(tmp_path, target)
    assert r.returncode == 0, r.stderr
    assert [c for c in calls if "|compose " in c] == [f"fileheron_dev|{_ROOT}|{call}"]
    assert all(c.split("|")[2].split()[0] in ("ps", "inspect") for c in calls if "|compose " not in c), calls


@pytest.mark.parametrize(
    ("project", "source"),
    [
        ("fileheron", "data/valkey"),
        ("fileheron", "data/updater-private"),
        ("fileheron_e2e", "data/db"),
        ("", "data"),
    ],
)
def test_the_dev_stack_refuses_a_data_dir_a_running_stack_uses(tmp_path: Path, project: str, source: str) -> None:
    """The project name kept the dev stack off a live stack's containers, not
    off its data: `make dev` in the live checkout ran a second Valkey on its AOF
    and a second root shim on its /state and /private, whose startup sweep fails
    an in-flight update."""
    rows = (("fileheron_dev", "fileheron_dev-db", "/elsewhere/data/db"), (project, "holder", f"{_ROOT}/{source}"))
    r, calls = _make(tmp_path, "dev", running=rows)
    assert r.returncode != 0
    assert "holder" in r.stderr and f"{_ROOT}/{source}" in r.stderr and "separate clone" in r.stderr, r.stderr
    assert not [c for c in calls if "|compose " in c], calls


@pytest.mark.parametrize(
    "running",
    [
        (),
        (("fileheron_dev", "fileheron_dev-redis", "{root}/data/valkey"),),
        (("fileheron", "fileheron-redis", "/opt/other-checkout/data/valkey"),),
        (("fileheron", "fileheron-backend", "{root}/data-old/files"), ("", "gate", "{root}")),
    ],
)
def test_the_dev_stack_starts_beside_stacks_on_other_data(tmp_path: Path, running) -> None:
    """Controls: its own containers (a second `make dev`), another checkout's
    data/, a sibling directory and the checkout itself (a test container) do
    not block it."""
    rows = tuple((p, n, s.format(root=_ROOT)) for p, n, s in running)
    r, calls = _make(tmp_path, "dev", running=rows)
    assert r.returncode == 0, r.stderr
    assert [c for c in calls if "|compose " in c] == [f"fileheron_dev|{_ROOT}|{_DEV} up"]
    assert any("|inspect " in c for c in calls) == bool(rows), "the mounts were not read"


def test_the_dev_stack_refuses_the_live_project(tmp_path: Path) -> None:
    r, calls = _make(tmp_path, "dev", "DEV_PROJECT=fileheron")
    assert r.returncode != 0
    assert "fileheron" in r.stderr and calls == []


def test_every_documented_dev_command_names_the_dev_project() -> None:
    """Typed by hand from the docs, a dev command without the name is the live
    project again."""
    found = []
    for name in ("README.md", "docs/developer-guide.md", "CONTRIBUTING.md", "docker-compose.dev.yml"):
        for line in (_ROOT / name).read_text(encoding="utf-8").splitlines():
            if "docker compose" in line and "docker-compose.dev.yml" in line:
                found.append(name)
                assert "COMPOSE_PROJECT_NAME=fileheron_dev " in line, f"{name}: {line.strip()}"
    # The dev commands moved from the README to the developer guide (2026-12-28).
    assert {"docs/developer-guide.md", "CONTRIBUTING.md"} <= set(found), (
        "vacuity guard: no documented dev command found"
    )


def _dev_services() -> dict:
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_constructor("!override", lambda loader, node: loader.construct_sequence(node))
    return yaml.load((_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8"), Loader=_Loader)["services"]  # noqa: S506


def test_every_service_the_dev_stack_builds_has_its_own_image_name() -> None:
    """Without one, compose tags the dev build with the release image's name
    (ghcr.io/...:<FH_TAG>) - or runs that local release image instead."""
    services = _dev_services()
    built = {name: svc for name, svc in services.items() if "build" in svc}
    assert {"backend", "worker", "frontend", "updater-shim"} <= set(built)
    images = {name: svc.get("image") for name, svc in built.items()}
    assert all(images.values()), f"built without an image name of its own: {images}"
    assert not [i for i in images.values() if i.split("/", 1)[0] == "ghcr.io"], images
    assert len(set(images.values())) == len(images), f"two services share an image name: {images}"


def _resolve(value: str, env: dict[str, str]) -> str:
    """compose's `${VAR}` and `${VAR:-default}`, nested defaults included."""
    pattern = re.compile(r"\$\{(\w+)(?::-([^${}]*))?\}")
    while m := pattern.search(value):
        value = value[: m.start()] + (env.get(m.group(1)) or m.group(2) or "") + value[m.end() :]
    return value


def _example_host_paths() -> dict[str, str]:
    return dict(
        line.split("=", 1)
        for line in (_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.startswith("UPDATER_HOST_")
    )


def test_the_example_env_names_no_install_directory() -> None:
    """.env.example pointed UPDATER_HOST_WORKSPACE/_STATE at /opt/fileHeron, and
    every setup that is `cp .env.example .env` - the README's by-hand install,
    the dev stack - handed its executor that path: another install's checkout
    where one lived there, a directory docker created empty where none did.
    Empty, compose falls back to the directory it is started from."""
    assert _example_host_paths() == {"UPDATER_HOST_WORKSPACE": "", "UPDATER_HOST_STATE": ""}


@pytest.mark.parametrize("stack", ["base", "dev"])
@pytest.mark.parametrize("host_root", [True, False])
def test_a_shim_started_from_the_example_env_hands_its_executor_this_checkout(host_root: bool, stack: str) -> None:
    """With the example's values, the shim's two host paths are the root its own
    data mounts use: COMPOSE_HOST_ROOT where set (`make dev` pins it to the
    checkout, the executor passes it on), else the working directory."""
    import yaml

    dotenv = _example_host_paths()
    clone = "/home/dev/fileHeron"
    env = {**dotenv, "PWD": clone, **({"COMPOSE_HOST_ROOT": clone} if host_root else {})}
    base = yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]["updater-shim"]
    overlay = (_dev_services()["updater-shim"].get("environment") or {}) if stack == "dev" else {}
    shim_env = {**base["environment"], **overlay}
    state_mount = next(v.rsplit(":", 1)[0] for v in base["volumes"] if v.endswith(":/state"))
    assert _resolve(shim_env["UPDATER_HOST_WORKSPACE"], env) == clone
    assert _resolve(shim_env["UPDATER_HOST_STATE"], env) == _resolve(state_mount, env) == f"{clone}/data/updater"


# --- audit 2026-09-24: an offsite copy that was configured and not written ----


def _offsite_section(dest: Path) -> str:
    """The real text of backup.sh's offsite push plus its closing verdict, run
    under bash with a stub `restic` - behaviour, not a grep."""
    src = (_ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
    push = src[src.index("# 6. Optional restic push") : src.index("# 7. Restic forget")]
    verdict = src[src.index('echo "[backup] done - $DEST"') :]
    (dest.parent / "data" / "updater").mkdir(parents=True, exist_ok=True)
    return f"set -euo pipefail\nROOT={dest.parent}\nDEST={dest}\nSTAMP=stamp\n" + push + verdict


def _run_offsite(tmp_path: Path, env: dict[str, str], restic_exit: int | None, docker: str = "exit 1"):
    """`docker`: the body of a stand-in docker (the record's fallback writer)."""
    import os
    import shutil
    import subprocess

    bindir = tmp_path / "bin"
    bindir.mkdir(parents=True)
    (bindir / "docker").write_text(f"#!/bin/sh\n{docker}\n")
    (bindir / "docker").chmod(0o755)
    dest = tmp_path / "backup"
    dest.mkdir()
    (dest / "manifest.txt").write_text("x")
    if restic_exit is not None:
        stub = bindir / "restic"
        stub.write_text(f"#!/bin/sh\nexit {restic_exit}\n")
        stub.chmod(0o755)
    # S603: argv is an absolute bash plus this repo's own script text - no
    # untrusted input. Same shape as tests/infra/test_deploy_scripts.py.
    bash = shutil.which("bash")
    assert bash, "bash is required to exercise backup.sh"
    return subprocess.run(  # noqa: S603
        [bash, "-c", _offsite_section(dest)],
        env={"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}", **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_an_unconfigured_offsite_is_announced_not_failed(tmp_path: Path) -> None:
    r = _run_offsite(tmp_path, {}, restic_exit=None)
    assert r.returncode == 0, r.stderr
    assert "local-only" in r.stdout


def test_a_configured_offsite_without_a_password_fails_the_run(tmp_path: Path) -> None:
    """It used to print one stderr line and exit 0, so OnFailure= never fired."""
    r = _run_offsite(tmp_path, {"BACKUP_RESTIC_REPO": "/tmp/repo"}, restic_exit=0)
    assert r.returncode == 1
    assert "no offsite copy" in r.stderr


def test_a_configured_offsite_without_restic_fails_the_run(tmp_path: Path) -> None:
    import shutil

    if shutil.which("restic"):
        pytest.skip("restic is installed here; the stub PATH cannot hide it")
    r = _run_offsite(
        tmp_path,
        {"BACKUP_RESTIC_REPO": "/tmp/repo", "BACKUP_RESTIC_PASSWORD": "pw"},
        restic_exit=None,
    )
    assert r.returncode == 1


def test_a_failed_push_fails_the_run_and_a_good_one_passes(tmp_path: Path) -> None:
    env = {"BACKUP_RESTIC_REPO": "/tmp/repo", "BACKUP_RESTIC_PASSWORD": "pw"}
    bad = _run_offsite(tmp_path / "bad", env, restic_exit=1)
    assert bad.returncode == 1
    assert "push failed" in bad.stderr
    good = _run_offsite(tmp_path / "good", env, restic_exit=0)
    assert good.returncode == 0, good.stderr


# --- the nightly backup as something an install can switch on -----------------
#
# The units carried one server's user and path and had to be edited before
# `cp`, so a fresh install had no backup until its operator found that step.

_OPS = _SCRIPTS / "ops"


def _render_units(tmp_path: Path, *args: str, project: str | None = None):
    """install-units.sh from a copy of scripts/ in a scratch install."""
    import os
    import pwd
    import shutil
    import subprocess

    try:
        pwd.getpwuid(os.getuid())
    except KeyError:
        # The script refuses an install owned by a uid without a name, rightly:
        # a unit needs a User=. CI's runner has one.
        pytest.skip("this uid has no user name here")

    root = tmp_path / "My-Install"
    shutil.copytree(_SCRIPTS, root / "scripts")
    if project:
        (root / ".env").write_text(f"DB_NAME=x\nCOMPOSE_PROJECT_NAME={project}\n")
    out = tmp_path / "units"
    r = subprocess.run(  # noqa: S603 - this repo's own script
        ["/bin/bash", str(root / "scripts" / "ops" / "install-units.sh"), f"--to={out}", *args],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return r, root, out


def _settings(unit: Path) -> str:
    """A unit file without its comments (they quote section names and placeholders)."""
    return "\n" + "\n".join(ln for ln in unit.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")) + "\n"


def test_the_unit_templates_name_no_server() -> None:
    units = sorted(_OPS.glob("fileheron-*.service"))
    assert units, "no unit template found - nothing was checked"
    for unit in units:
        body = "\n".join(ln for ln in unit.read_text(encoding="utf-8").splitlines() if not ln.startswith("#"))
        assert "/opt/" not in body and "/home/" not in body, unit.name
        assert re.search(r"^User=@USER@$", body, re.M) and re.search(r"^Group=@GROUP@$", body, re.M), unit.name
        assert "@INSTALL_DIR@/scripts/" in body, unit.name


def test_the_units_are_written_for_this_install(tmp_path: Path) -> None:
    import os
    import pwd

    r, root, out = _render_units(tmp_path)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in out.iterdir()) == [
        "fileheron-alert-failure@.service",
        "fileheron-backup.service",
        "fileheron-backup.timer",
    ]
    service = _settings(out / "fileheron-backup.service")
    me = pwd.getpwuid(os.getuid()).pw_name
    assert f"\nUser={me}\n" in service
    assert f"\nWorkingDirectory={root}\n" in service and f"\nExecStart={root}/scripts/backup.sh\n" in service
    unit_section = service.split("[Service]")[0]
    assert "\nOnFailure=fileheron-alert-failure@%n.service\n" in unit_section, "systemd reads OnFailure in [Unit] only"
    assert f"ExecStart={root}/scripts/ops/notify_failure.sh %i" in _settings(out / "fileheron-alert-failure@.service")
    for unit in out.iterdir():
        assert not re.search(r"@[A-Z_]+@", _settings(unit)), unit.name


def test_a_second_installs_units_carry_its_project_name(tmp_path: Path) -> None:
    r, _, out = _render_units(tmp_path, "--drill", project="kanzlei-test")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in out.iterdir()) == [
        "kanzlei-test-alert-failure@.service",
        "kanzlei-test-backup.service",
        "kanzlei-test-backup.timer",
        "kanzlei-test-restore-drill.service",
        "kanzlei-test-restore-drill.timer",
    ]
    for name in ("backup", "restore-drill"):
        assert "\nOnFailure=kanzlei-test-alert-failure@%n.service\n" in _settings(out / f"kanzlei-test-{name}.service")
    # The failure notifier names its alert by what the unit is, whatever its prefix.
    notify = (_OPS / "notify_failure.sh").read_text(encoding="utf-8")
    assert "*restore-drill*)" in notify and "*backup*)" in notify


def test_installing_units_needs_root_and_says_so(tmp_path: Path) -> None:
    import os
    import pwd
    import shutil
    import subprocess

    if os.getuid() == 0:
        pytest.skip("runs as root here")
    try:
        pwd.getpwuid(os.getuid())
    except KeyError:
        pytest.skip("this uid has no user name here")
    root = tmp_path / "inst"
    shutil.copytree(_SCRIPTS, root / "scripts")
    r = subprocess.run(  # noqa: S603 - this repo's own script
        ["/bin/bash", str(root / "scripts" / "ops" / "install-units.sh")], capture_output=True, text=True, timeout=30
    )
    assert r.returncode == 1 and "sudo" in r.stderr, r.stderr


# --- what a backup does not hold, and what a restore proves --------------------
#
# Everything the app encrypts hangs on JWT_SECRET in .env, and .env is not in a
# backup. An operator learnt that from a comment inside backup.sh; restore.sh
# ended on "done - verify by signing in", and signing in works with the wrong
# secret.


def _last_backup(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "data" / "updater" / "last_backup.json").read_text())


@pytest.mark.parametrize(
    ("env", "restic_exit", "offsite"),
    [
        ({}, None, None),
        ({"BACKUP_RESTIC_REPO": "/tmp/repo", "BACKUP_RESTIC_PASSWORD": "pw"}, 0, True),
        ({"BACKUP_RESTIC_REPO": "/tmp/repo", "BACKUP_RESTIC_PASSWORD": "pw"}, 1, False),
    ],
)
def test_a_backup_says_what_it_does_not_hold_and_records_its_run(tmp_path: Path, env, restic_exit, offsite) -> None:
    r = _run_offsite(tmp_path, env, restic_exit=restic_exit)
    assert "NOT in this backup" in r.stdout and ".env (JWT_SECRET)" in r.stdout, r.stdout
    record = _last_backup(tmp_path)
    assert record["offsite"] is offsite and record["name"] == "stamp", record
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["finished_at"])
    mode = (tmp_path / "data" / "updater" / "last_backup.json").stat().st_mode & 0o777
    assert mode == 0o644, "the backend's uid reads it"


def test_a_backup_that_cannot_record_its_run_still_succeeds(tmp_path: Path) -> None:
    state = tmp_path / "data" / "updater"
    state.mkdir(parents=True)
    state.chmod(0o555)
    try:
        r = _run_offsite(tmp_path, {}, restic_exit=None)
    finally:
        state.chmod(0o755)
    assert r.returncode == 0, r.stderr
    assert "could not record this run" in r.stdout
    assert not list(state.iterdir())


def test_an_account_that_cannot_write_the_state_directory_records_through_a_container(tmp_path: Path) -> None:
    """data/updater belongs to uid 1000. Run by another account, the backup
    could not leave its record and the status page said "no backup yet" for
    good. The stand-in docker does what the helper container does."""
    state = tmp_path / "data" / "updater"
    state.mkdir(parents=True)
    state.chmod(0o555)
    seen = tmp_path / "record-from-container.json"
    try:
        r = _run_offsite(tmp_path, {}, restic_exit=None, docker=f'echo "$*" > "{seen}.args"; cat > "{seen}"')
    finally:
        state.chmod(0o755)
    assert r.returncode == 0, r.stderr
    assert "could not record this run" not in r.stdout
    args = Path(f"{seen}.args").read_text()
    assert (
        args.startswith(f"run --rm -i -v {state}:/d alpine:")
        and "mv /d/last_backup.json.tmp /d/last_backup.json" in args
    )
    assert json.loads(seen.read_text())["name"] == "stamp"


def test_restore_empties_the_data_directories_through_a_container(tmp_path: Path) -> None:
    """The files belong to uid 1000. `rm -rf` as the account that ran the script
    failed for any other account that is not root - after `docker compose down`,
    so the stack was stopped and nothing was restored (F-046)."""
    import os

    root, backup, env = _tree_backup(tmp_path, {"a.bin": b"a"})
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    log = Path(env["DOCKER_LOG"]).read_text().splitlines()
    wipe = next(i for i, line in enumerate(log) if "rm -rf /d/files /d/quarantine" in line)
    assert log[wipe].startswith(f"docker run --rm -v {root}/data:/d alpine:"), log[wipe]
    assert log[wipe].endswith(f" {os.getuid()}:{os.getgid()}"), (
        "the empty directories go to the caller, who copies next"
    )
    assert log.index("docker compose down") < wipe
    src = (_SCRIPTS / "restore.sh").read_text(encoding="utf-8")
    assert "rm -rf data/" not in src, "restore.sh deletes data as the calling account again"
    assert (root / "data" / "files" / "a.bin").read_bytes() == b"a"
    assert not (root / "data" / "files" / "sentinel.bin").exists()


def test_restore_checks_what_it_restored(tmp_path: Path) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "the restored data checks out" in r.stdout
    log = Path(env["DOCKER_LOG"]).read_text().splitlines()
    up = log.index("docker compose up -d")
    cp = next(i for i, line in enumerate(log) if line.startswith("docker cp ") and "restore_validate.py" in line)
    run = log.index("docker compose exec -T backend python scripts/restore_validate.py")
    assert up < cp < run, log
    assert log[cp].endswith(" fileheron-backend:/app/scripts/restore_validate.py")


def test_restore_says_plainly_when_the_secret_does_not_match(tmp_path: Path) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    said = "  FAIL: encrypted fields decrypt - JWT_SECRET does not match the one these rows were encrypted under"
    r = _run_restore(root, backup, {**env, "STUB_VALIDATE_RC": "1", "STUB_VALIDATE_OUT": said})
    assert r.returncode == 1, r.stdout + r.stderr
    assert said in r.stdout, "the validator's own lines stay on screen"
    assert "does NOT check out" in r.stderr and "Put the original" in r.stderr and f"{root}/.env" in r.stderr, r.stderr
    assert "checks out. Sign in" not in r.stdout


def test_restore_explains_the_secret_only_when_the_secret_is_what_failed(tmp_path: Path) -> None:
    """The first real run restored an install without an account: the one failed
    check was "no users", and the restore explained JWT_SECRET under it."""
    root, backup, env = _db_only_backup(tmp_path)
    said = "  FAIL: the restored database holds accounts - no users: the backup restored an empty instance"
    r = _run_restore(root, backup, {**env, "STUB_VALIDATE_RC": "1", "STUB_VALIDATE_OUT": said})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "does NOT check out" in r.stderr and "JWT_SECRET" not in r.stderr, r.stderr


def test_restore_does_not_claim_success_for_a_backend_that_never_comes_up(tmp_path: Path) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    r = _run_restore(root, backup, {**env, "STUB_BACKEND_HEALTH": "starting"})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "could not be checked" in r.stderr
    assert "restore_validate.py" not in Path(env["DOCKER_LOG"]).read_text()


def test_local_retention_runs_before_the_push() -> None:
    """A failed push used to abort the run before retention, so a restic outage
    left one more full copy of data/ on the data disk every night."""
    src = (_ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
    assert src.index("# 5. Local retention") < src.index("# 6. Optional restic push")


def test_retention_removes_only_backups_under_an_install_path_with_a_space(tmp_path: Path) -> None:
    """The real retention loop, run under bash below a path with a space in it.

    It ended in `| xargs -r rm -rf`, and xargs splits on blanks: for
    `<x>/my apps/fileHeron/backups/<stamp>/` it removed `<x>/my` - whatever
    directory happened to carry that name - and never the old backup. Found on
    2026-12-13 by reading; `install.sh --dir=` takes any path, and shellcheck
    has nothing to say about a pipe into xargs."""
    import shutil
    import subprocess

    src = (_ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
    start = src.index('for d in "$ROOT"/backups/*/; do')
    end = src.index("# Sweep abandoned stages")
    assert "rm -rf" in src[start:end], "vacuity guard: the retention loop moved"

    root = tmp_path / "my apps" / "fileHeron"
    stamps = [f"2026-12-{day:02d}_020000" for day in range(1, 10)]
    for stamp in stamps:
        (root / "backups" / stamp).mkdir(parents=True)
        (root / "backups" / stamp / "manifest.txt").write_text("x")
    (root / "backups" / "pre-update").mkdir()  # no manifest: never counted, never removed
    (root / "backups" / "2026-12-10_020000").mkdir()  # an interrupted night, likewise
    bystander = tmp_path / "my"
    bystander.mkdir()
    (bystander / "keep.txt").write_text("not a backup")

    bash = shutil.which("bash")
    assert bash
    script = 'set -euo pipefail\ncd "$ROOT"\n' + src[start:end]
    r = subprocess.run(  # noqa: S603 - this repo's own script text
        [bash, "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={"ROOT": str(root), "PATH": "/usr/bin:/bin"},
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert (bystander / "keep.txt").exists(), "retention removed a directory outside backups/"
    left = sorted(p.name for p in (root / "backups").iterdir())
    assert left == [*stamps[2:], "2026-12-10_020000", "pre-update"], left


# --- 2026-09-29: every nightly db.sql was world-readable ---------------------


def test_a_backup_is_written_owner_only(tmp_path: Path) -> None:
    """The real head of backup.sh - everything up to the staging directory and
    its trap - run under bash from a copy, then a file written into $DEST the
    way the dump is. Under the default umask db.sql was 0644 in a 0755
    directory, readable by every local account."""
    import os
    import shutil
    import subprocess

    src = (_ROOT / "scripts" / "backup.sh").read_text(encoding="utf-8")
    trap = "trap 'rm -rf \"$DEST\"' EXIT\n"
    head = src[: src.index(trap) + len(trap)]
    assert "umask" not in src[len(head) :], "a later umask would loosen what the head sets"
    probe = tmp_path / "scripts" / "backup_head.sh"
    probe.parent.mkdir()
    shutil.copytree(_SCRIPTS / "lib", probe.parent / "lib")
    probe.write_text(head + ': > "$DEST/db.sql"\nstat -c %a "$ROOT/backups" "$DEST" "$DEST/db.sql"\n')
    bash = shutil.which("bash")
    assert bash, "bash is required to exercise backup.sh"
    # S603: an absolute bash running this repo's own script text.
    r = subprocess.run(  # noqa: S603
        [bash, str(probe)],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "DB_ROOT_PASSWORD": "x"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    # The head also says which compose project it acts on; the modes are stat's.
    assert r.stdout.split()[-3:] == ["700", "700", "600"], r.stdout


# --- 2026-09-25: the drill ignored a caller's FH_TAG ------------------------


def _drill_env_section() -> str:
    """The real text of the drill's .env loading, from its header comment up to
    the isolated-environment block - run under bash, not grepped."""
    src = (_ROOT / "scripts" / "restore_drill_e2e.sh").read_text(encoding="utf-8")
    start = src.index("# --- load secrets/config from .env")
    end = src.index("# --- isolated environment for every compose call")
    return (
        'set -euo pipefail\nlog() { echo "[drill] $*"; }\n'
        + src[start:end]
        + "bash -c 'echo \"CHILD_SEES=${FH_TAG-unset}\"'\n"
    )


def _run_drill_env(tmp_path: Path, dotenv: str, env: dict[str, str]):
    import os
    import shutil
    import subprocess

    (tmp_path / ".env").write_text(dotenv)
    # S603: argv is an absolute bash plus this repo's own script text - no
    # untrusted input. Same shape as the offsite tests above.
    bash = shutil.which("bash")
    assert bash, "bash is required to exercise restore_drill_e2e.sh"
    r = subprocess.run(  # noqa: S603
        [bash, "-c", _drill_env_section()],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


_DOTENV = "DB_ROOT_PASSWORD=x\nFH_TAG=v2.17.2\n"


def test_the_drill_honours_a_caller_fh_tag_over_dotenv(tmp_path: Path) -> None:
    """`FH_TAG=v2.18.0 scripts/restore_drill_e2e.sh` restored into v2.17.2 -
    the tag .env pinned - and passed, validating a schema head the release under
    test never had."""
    out = _run_drill_env(tmp_path, _DOTENV, {"FH_TAG": "v2.18.0"})
    assert "CHILD_SEES=v2.18.0" in out, out
    assert "drilling images FH_TAG=v2.18.0" in out, out


def test_the_drill_still_takes_dotenv_when_the_caller_says_nothing(tmp_path: Path) -> None:
    """The weekly timer sets no FH_TAG: it must keep drilling the version this
    host runs, which is .env's."""
    out = _run_drill_env(tmp_path, _DOTENV, {})
    assert "CHILD_SEES=v2.17.2" in out, out


def test_the_drill_defaults_to_latest(tmp_path: Path) -> None:
    """No tag anywhere, or an exported-but-empty one, resolves to `latest`, as
    in deploy.sh (compose itself has no default)."""
    assert "CHILD_SEES=latest" in _run_drill_env(tmp_path, "DB_ROOT_PASSWORD=x\n", {})
    assert "CHILD_SEES=latest" in _run_drill_env(tmp_path, _DOTENV, {"FH_TAG": ""})


# --- restore.sh on a pre-update (database-only) backup ---------------------------
#
# The in-app updater's pre-update backup holds db.sql + redis.rdb and no tarballs.
# restore.sh used to wipe data/files FIRST and only then fail on the missing
# files.tar.gz - every upload destroyed on the way to an error. It now decides
# what the backup holds from the manifest, before the prompt and before `down`.
# These run the real script under bash with a stub `docker` that answers the
# redis loader's probes.

_STUB_DOCKER = """#!/bin/sh
echo "docker $*" >> "$DOCKER_LOG"
case "$*" in
  *"healthcheck.sh"*) [ -z "${STUB_DB_NEVER_READY:-}" ] || exit 1 ;;
  "compose ps -q redis") echo cid ;;
  "inspect --format {{.Image}} cid") echo sha256:the-service-image ;;
  inspect*/var/lib/mysql*) [ -z "${STUB_DB_DATA:-}" ] || echo "$STUB_DB_DATA" ;;
  # The wipe of data/files and data/quarantine runs in a helper container;
  # the stub does what that container does, on the mounted directory ($4).
  "run --rm -v "*":/d alpine:"*" sh -c rm -rf /d/files /d/quarantine"*)
      d=${4%:/d}; rm -rf "$d/files" "$d/quarantine"; mkdir -p "$d/files" "$d/quarantine" ;;
  "inspect -f {{.State.Health.Status}} "*-backend) echo "${STUB_BACKEND_HEALTH:-healthy}" ;;
  *"python scripts/restore_validate.py") echo "${STUB_VALIDATE_OUT:-  PASS: all checks}"; exit "${STUB_VALIDATE_RC:-0}" ;;
  *"redis-cli DBSIZE"*) echo "${STUB_DBSIZE:-3}" ;;
  *"valkey-check-rdb"*) [ -n "${STUB_RDB_CHECK:-}" ] && cat "$STUB_RDB_CHECK" ;;
  *"CONFIG SET appendonly yes"*) echo OK ;;
  *"INFO persistence"*) printf 'aof_enabled:1\\naof_rewrite_in_progress:0\\naof_last_bgrewrite_status:ok\\n' ;;
esac
exit 0
"""


def _restore_fixture(tmp_path: Path, artifacts: dict[str, bytes]) -> tuple[Path, Path, dict[str, str]]:
    import hashlib
    import shutil

    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(_SCRIPTS / "restore.sh", root / "scripts" / "restore.sh")
    shutil.copytree(_SCRIPTS / "lib", root / "scripts" / "lib")
    (root / ".env").write_text("DB_ROOT_PASSWORD=x\n")
    (root / "data" / "files").mkdir(parents=True)
    (root / "data" / "files" / "sentinel.bin").write_text("an upload\n")
    (root / "data" / "redis").mkdir(parents=True)
    backup = tmp_path / "backup"
    backup.mkdir()
    lines = []
    for name, data in artifacts.items():
        (backup / name).write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (backup / "manifest.txt").write_text("".join(lines))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(_STUB_DOCKER)
    (bindir / "docker").chmod(0o755)
    # The readiness loops sleep between probes; a probe the stub refuses would
    # otherwise wait out the real budget.
    (bindir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "sleep").chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("")
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "DOCKER_LOG": str(log)}
    return root, backup, env


def _run_restore(root: Path, backup: Path, env: dict[str, str]):
    import subprocess

    return subprocess.run(  # noqa: S603 - this repo's own script, stub docker on PATH
        ["/bin/bash", str(root / "scripts" / "restore.sh"), str(backup)],
        input="restore\n",
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _tarball(tmp_path: Path, tree: str, member: str) -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"restored\n"
        info = tarfile.TarInfo(f"{tree}/{member}")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# --- which install a script acts on -------------------------------------------
#
# Two installs on one host both answered to `fileheron`: .env.example ships that
# name, and backup.sh / restore.sh sourced .env over whatever the caller had set
# for the run. A backup run in a second install's directory logged into the
# FIRST install's database (2026-12-26; the password differed, so it was
# refused), and restore.sh would have stopped that stack and wiped its files.


def _db_only_backup(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    return _restore_fixture(tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"REDIS0011"})


def test_restore_refuses_a_stack_that_is_another_installs(tmp_path: Path) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    other = tmp_path / "other-install" / "data" / "db"
    other.mkdir(parents=True)
    (root / "data" / "db").mkdir()
    r = _run_restore(root, backup, {**env, "STUB_DB_DATA": str(other)})
    assert r.returncode == 2, r.stdout + r.stderr
    assert "is not this install" in r.stderr and str(other) in r.stderr, r.stderr
    assert "Type 'restore'" not in r.stdout, "refused before the prompt"
    log = Path(env["DOCKER_LOG"]).read_text()
    assert "compose" not in log and "docker run" not in log, log
    assert (root / "data" / "files" / "sentinel.bin").exists()


def test_restore_names_its_project_and_proceeds_on_its_own_stack(tmp_path: Path) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    (root / "data" / "db").mkdir()
    link = tmp_path / "link-to-root"
    link.symlink_to(root)
    r = _run_restore(root, backup, {**env, "STUB_DB_DATA": str(link / "data" / "db")})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "compose project 'fileheron' (database container fileheron-db)" in r.stdout
    assert r.stdout.index("compose project") < r.stdout.index("WARNING: this will DELETE")


@pytest.mark.parametrize(("caller", "expected"), [("second_install", "second_install"), (None, "from_dotenv")])
def test_the_callers_project_name_beats_dotenv(tmp_path: Path, caller: str | None, expected: str) -> None:
    root, backup, env = _db_only_backup(tmp_path)
    (root / ".env").write_text("DB_ROOT_PASSWORD=x\nCOMPOSE_PROJECT_NAME=from_dotenv\n")
    if caller:
        env = {**env, "COMPOSE_PROJECT_NAME": caller}
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"compose project '{expected}' (database container {expected}-db)" in r.stdout
    assert f"{expected}-db" in Path(env["DOCKER_LOG"]).read_text()


def test_backup_and_restore_resolve_the_install_the_same_way() -> None:
    for name in ("backup.sh", "restore.sh"):
        src = (_SCRIPTS / name).read_text(encoding="utf-8")
        assert 'fh_load_env "$ROOT/.env"' in src, name
        assert "source .env" not in src and ". ./.env" not in src, f"{name} reads .env over the caller's environment"
        guard = src.index("fh_require_own_stack")
        assert guard < src.index("docker compose"), f"{name} runs compose before it knows whose stack it is"


def test_a_database_backup_restores_without_touching_the_files(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path,
        {
            "db.sql": b"-- dump\n-- Dump completed\n",
            "redis.rdb": b"REDIS0012",
            "KIND": b"kind=pre-update\ncomponents=db,redis\n",
        },
    )
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (root / "data" / "files" / "sentinel.bin").read_text() == "an upload\n"
    assert "data/files and data/quarantine are NOT touched" in r.stdout
    assert "kind=pre-update" in r.stdout
    log = Path(env["DOCKER_LOG"]).read_text()
    assert "chown -R 1000:1000 /d/files" not in log
    assert "compose up -d redis" in log and "compose up -d db" in log


def test_a_full_backup_still_replaces_the_files(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path,
        {
            "db.sql": b"-- dump\n",
            "files.tar.gz": _tarball(tmp_path, "files", "2026/09/a.bin"),
            "quarantine.tar.gz": _tarball(tmp_path, "quarantine", "q.bin"),
            "redis.rdb": b"REDIS0012",
        },
    )
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (root / "data" / "files" / "sentinel.bin").exists()
    assert (root / "data" / "files" / "2026" / "09" / "a.bin").read_text() == "restored\n"


# --- the redis loader runs the service's image (audit I1-15) ---------------------
#
# Both scripts ran `valkey/valkey:9.2.1-alpine3.24` by tag beside the digest pin
# in docker-compose.yml, and the next pin bump would have edited compose only:
# the loader would then read RDBs from a newer Valkey with the old one, under
# relaxed mode. They now take the image the redis service container was created
# from.

_LOADER_RUN = re.compile(r'docker run -d --rm --name "\$REDIS_LOADER" .*?/data (\S+)[\s\\]*valkey-server', re.S)


def test_the_restore_loader_runs_the_services_own_image(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"REDIS0012", "KIND": b"kind=pre-update\n"}
    )
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    log = Path(env["DOCKER_LOG"]).read_text()
    assert "docker run -d --rm --name fileheron-redis-restore -v " in log, "vacuity guard: no loader ran"
    assert "/data sha256:the-service-image valkey-server " in log, log


def test_the_drill_loader_runs_the_services_own_image(tmp_path: Path) -> None:
    """The drill's text from the service container's id up to the loader's
    `docker run`, under bash with `dc` and `docker` logging what they are asked."""
    import shutil
    import subprocess

    src = (_SCRIPTS / "restore_drill_e2e.sh").read_text(encoding="utf-8")
    start = src.index('REDIS_CID="$(dc ps -q redis)"')
    end = src.index("valkey-server --appendonly no", start)
    end = src.index("\n", end) + 1
    log = tmp_path / "docker.log"
    script = (
        "set -euo pipefail\n"
        'fail() { echo "[drill] FAIL: $*" >&2; exit 1; }\n'
        'dc() { [ "$*" = "ps -q redis" ] && echo cid; return 0; }\n'
        f'docker() {{ echo "docker $*" >> "{log}"; '
        '[ "$*" = "inspect --format {{.Image}} cid" ] && echo sha256:the-service-image; return 0; }\n'
        "PROJECT=p WORKSPACE=/w BACKUP=/b\n" + src[start:end]
    )
    bash = shutil.which("bash")
    assert bash
    r = subprocess.run(  # noqa: S603 - this repo's own script text
        [bash, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert r.returncode == 0, r.stdout + r.stderr
    loader = "docker run -d --rm --name p-redis-restore -v /w/data/valkey:/data sha256:the-service-image valkey-server "
    assert loader in log.read_text(), log.read_text()


@pytest.mark.parametrize("script", ["restore.sh", "restore_drill_e2e.sh"])
def test_no_loader_names_an_image_of_its_own(script: str) -> None:
    src = (_SCRIPTS / script).read_text(encoding="utf-8")
    runs = _LOADER_RUN.findall(src)
    assert runs == ['"$REDIS_IMAGE"'], runs
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if "valkey/valkey" in ln], f"{script} names a valkey image again"


def test_a_backup_of_neither_shape_changes_nothing(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path,
        {
            "db.sql": b"-- dump\n",
            "files.tar.gz": _tarball(tmp_path, "files", "a.bin"),
        },
    )
    r = _run_restore(root, backup, env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert Path(env["DOCKER_LOG"]).read_text() == "", "nothing may run before the shape is known"
    assert (root / "data" / "files" / "sentinel.bin").exists()


# --- a snapshot whose keys have all expired is not an empty snapshot ------------
#
# 2026-12-06: the weekly drill failed "redis restored 0 keys ... the snapshot is
# empty or was not loaded" on a sound 41 KB snapshot of 161 keys. Since the move
# to Valkey every key in the dataset carries a TTL (ARQ results live an hour),
# the drill runs ~1.5 h after the backup, and a loading server drops expired
# keys - so DBSIZE was 0 and the control blamed the backup. The verdict now reads
# valkey-check-rdb's counts. These outputs are verbatim from valkey 9.2.1 on the
# reference host's backups (the second is a Redis 8 RDB from before the move).

_CHECK_ALL_EXPIRED = """[offset 0] Checking RDB file /data/dump.rdb
[offset 80] AUX FIELD aof-base = '0'
[offset 41431] Checksum OK
[offset 41431] \\o/ RDB looks OK! \\o/
[info] 161 keys read
[info] 161 expires
[info] 161 already expired
[info] 0 functions
"""
_CHECK_THREE_LIVE = """[offset 41491] \\o/ RDB looks OK, but loading requires config 'rdb-version-check relaxed'
[info] 164 keys read
[info] 161 expires
[info] 161 already expired
[info] 0 functions
"""
_CHECK_EMPTY = """[offset 0] Checking RDB file /data/dump.rdb
[info] 0 keys read
[info] 0 expires
[info] 0 already expired
[info] 0 functions
"""


def _run_drill_redis_verdict(tmp_path: Path, dbsize: int, check: str | None, check_exit: int = 0):
    """The real text of the drill's redis verdict, from the check-rdb read up to
    the AOF rebuild, under bash with `docker` answering as valkey-check-rdb."""
    import shutil
    import subprocess

    src = (_ROOT / "scripts" / "restore_drill_e2e.sh").read_text(encoding="utf-8")
    start = src.index("# What the snapshot HOLDS")
    end = src.index("# Rebuild the AOF from what was just loaded")
    (tmp_path / "check.txt").write_text(check or "")
    script = (
        "set -euo pipefail\n"
        'log() { echo "[drill] $*"; }\n'
        'fail() { echo "[drill] FAIL: $*" >&2; exit 1; }\n'
        "loader_down() { echo LOADER_DOWN; }\n"
        f'docker() {{ cat "{tmp_path}/check.txt"; return {check_exit}; }}\n'
        f"REDIS_KEYS={dbsize} REDIS_LOADER=loader BACKUP=/b\n" + src[start:end] + "echo REACHED_AOF\n"
    )
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(  # noqa: S603 - this repo's own script text
        [bash, "-c", script], capture_output=True, text=True, timeout=30
    )


def test_the_drill_passes_a_snapshot_whose_keys_all_expired(tmp_path: Path) -> None:
    r = _run_drill_redis_verdict(tmp_path, 0, _CHECK_ALL_EXPIRED)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "REACHED_AOF" in r.stdout
    assert "loaded 0 of 161 keys in the snapshot (161 expired since the backup)" in r.stdout
    assert "LOADER_DOWN" not in r.stdout


def test_the_drill_fails_a_snapshot_that_was_not_loaded(tmp_path: Path) -> None:
    r = _run_drill_redis_verdict(tmp_path, 0, _CHECK_THREE_LIVE)
    assert r.returncode == 1
    assert "holds 3 unexpired - the snapshot was not loaded" in r.stderr
    assert "LOADER_DOWN" in r.stdout


def test_the_drill_fails_an_empty_snapshot(tmp_path: Path) -> None:
    r = _run_drill_redis_verdict(tmp_path, 0, _CHECK_EMPTY)
    assert r.returncode == 1
    assert "holds 0 keys" in r.stderr


def test_the_drill_fails_when_check_rdb_rejects_or_says_nothing(tmp_path: Path) -> None:
    r = _run_drill_redis_verdict(tmp_path, 0, "--- RDB ERROR DETECTED ---\n", check_exit=1)
    assert r.returncode == 1 and "valkey-check-rdb rejected" in r.stderr
    r = _run_drill_redis_verdict(tmp_path, 5, "garbage\n")
    assert r.returncode == 1 and "printed no key counts" in r.stderr


def test_the_drill_still_passes_an_ordinary_load(tmp_path: Path) -> None:
    r = _run_drill_redis_verdict(tmp_path, 3, _CHECK_THREE_LIVE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "REACHED_AOF" in r.stdout


def test_the_drills_restart_check_allows_an_all_expired_snapshot() -> None:
    drill = (_SCRIPTS / "restore_drill_e2e.sh").read_text()
    assert '[ "$REDIS_KEYS" -gt 0 ] && [ "$REDIS_KEYS_AFTER" -eq 0 ]' in drill, (
        "an all-expired snapshot loads as 0 and restarts as 0; failing that is the same false alarm"
    )


def test_restore_reports_an_all_expired_snapshot_without_a_warning(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"VALKEY081", "KIND": b"kind=pre-update\n"}
    )
    (tmp_path / "check.txt").write_text(_CHECK_ALL_EXPIRED)
    env |= {"STUB_DBSIZE": "0", "STUB_RDB_CHECK": str(tmp_path / "check.txt")}
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all 161 keys in the snapshot have expired since the backup" in r.stdout
    assert "WARNING" not in r.stderr


def test_restore_warns_on_a_snapshot_that_was_not_loaded(tmp_path: Path) -> None:
    root, backup, env = _restore_fixture(
        tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"VALKEY081", "KIND": b"kind=pre-update\n"}
    )
    (tmp_path / "check.txt").write_text(_CHECK_THREE_LIVE)
    env |= {"STUB_DBSIZE": "0", "STUB_RDB_CHECK": str(tmp_path / "check.txt")}
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "holds 3 unexpired - the snapshot was not loaded" in r.stderr


@pytest.mark.parametrize("script", ["e2e.sh", "docs-screenshots.sh"])
def test_the_throwaway_stacks_compose_works_after_the_scripts_cd_into_e2e(script: str) -> None:
    """Both scripts `cd e2e` to run Playwright, and their health check and EXIT
    trap teardown call `compose` after that. With `-f docker-compose.yml`
    relative, every such call failed with "no such file": e2e.sh's capability
    check read the empty answer as "all healthy", and the teardown never took the
    stack down (found 2026-12-07, a local run left all nine containers up).
    Runs the script's own `compose` from e2e/ with `docker` stubbed out and
    checks that every compose file it names exists from there."""
    import os
    import shutil
    import subprocess

    src = (_SCRIPTS / script).read_text(encoding="utf-8")
    m = re.search(r"^compose\(\) \{\n.*?^\}\n", src, re.M | re.S)
    assert m, f"vacuity guard: {script} no longer defines compose()"
    assert re.search(r"^cd e2e$", src, re.M), f"vacuity guard: {script} no longer runs from e2e/"
    bash = shutil.which("bash")
    assert bash, "bash is required"
    probe = (
        f"ROOT={_ROOT}\n"
        + 'docker() { for a in "$@"; do printf "%s\\n" "$a"; done; }\n'
        + m.group(0)
        + "cd e2e && compose ps\n"
    )
    # S603: an absolute bash plus this repo's own script text - no untrusted input.
    r = subprocess.run(  # noqa: S603
        [bash, "-c", probe],
        cwd=_ROOT,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    args = r.stdout.splitlines()
    files = [args[i + 1] for i, a in enumerate(args) if a == "-f"]
    assert len(files) >= 2, args
    for f in files:
        assert (_ROOT / "e2e" / f).resolve().is_file(), f"{script}: compose names {f}, which does not exist from e2e/"


# --- audit 2026-12 (I1-06, I1-10, I1-13, I1-19): the drill, restore and backup ---
#
# The nightly backup keeps data/files and data/quarantine as trees copied with
# `rsync --link-dest` (scripts/lib/backup-tree.sh), not as gzipped tarballs: seven
# full tarballs on the data disk did not scale, and gzip over ciphertext ran past
# the unit's timeout. Each test runs the scripts' own text under bash.

_TREE_LIB = _SCRIPTS / "lib" / "backup-tree.sh"
# Names a line-oriented index would mangle.
_ODD_NAMES = ("plain.bin", "sp ace.bin", "new\nline.bin", "back\\slash.bin", "tab\there.bin")


def _bash(script: str, *, cwd: Path | None = None, env: dict[str, str] | None = None):
    import os
    import shutil
    import subprocess

    bash = shutil.which("bash")
    assert bash, "bash is required to exercise the ops scripts"
    # S603: an absolute bash running this repo's own script text.
    return subprocess.run(  # noqa: S603
        [bash, "-c", script],
        cwd=cwd,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(env or {})},
        capture_output=True,
        text=True,
        timeout=60,
    )


def _index(backup: Path, tree: str, prev: Path | None = None) -> None:
    r = _bash(f'set -euo pipefail\n. "{_TREE_LIB}"\ntree_index "{backup}" "{tree}" "{prev or ""}"\n')
    assert r.returncode == 0, r.stderr


def _manifest(dest: Path) -> None:
    """backup.sh's own step 4, so the restore and drill tests read what it writes."""
    src = (_SCRIPTS / "backup.sh").read_text(encoding="utf-8")
    section = src[src.index("# 4. Manifest with sha256s.") : src.index("# 4b. Promote")]
    r = _bash(f'set -euo pipefail\nDEST="{dest}"\n' + section)
    assert r.returncode == 0, r.stderr


def _verify(backup: Path, tree: str):
    return _bash(f'. "{_TREE_LIB}"\ntree_verify "{backup}" "{tree}"\n')


def _records(index: Path) -> dict[str, tuple[str, str]]:
    """path -> (sha256, device:inode), from the NUL-terminated index."""
    out = {}
    for rec in index.read_bytes().split(b"\0"):
        if rec:
            digest, key, path = rec.decode().split("\t", 2)
            out[path] = (digest, key)
    return out


def _tree(root: Path, tree: str, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        p = root / tree / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def test_a_tree_index_lists_every_file_by_its_bytes_whatever_its_name(tmp_path: Path) -> None:
    import hashlib

    backup = tmp_path / "b"
    files = {f"2026/09/{n}": n.encode() for n in _ODD_NAMES}
    _tree(backup, "files", files)
    _index(backup, "files")
    recs = _records(backup / "files.index")
    assert {p: d for p, (d, _k) in recs.items()} == {
        f"files/{n}": hashlib.sha256(data).hexdigest() for n, data in files.items()
    }
    assert _verify(backup, "files").returncode == 0


def test_tree_verify_finds_a_changed_a_missing_and_an_extra_file(tmp_path: Path) -> None:
    backup = tmp_path / "b"
    _tree(backup, "files", {n: n.encode() for n in _ODD_NAMES})
    _index(backup, "files")
    (backup / "files" / "new\nline.bin").write_bytes(b"bit rot")
    r = _verify(backup, "files")
    assert r.returncode == 1 and "missing or changed" in r.stderr, r.stderr
    _index(backup, "files")
    (backup / "files" / "sp ace.bin").unlink()
    assert _verify(backup, "files").returncode == 1
    _index(backup, "files")
    (backup / "files" / "stray.bin").write_bytes(b"x")
    r = _verify(backup, "files")
    assert r.returncode == 1 and "holds 5 files" in r.stderr and "lists 4" in r.stderr, r.stderr


def test_a_hard_linked_file_takes_its_hash_from_the_previous_index(tmp_path: Path) -> None:
    """The point of --link-dest: a night costs what changed. A file rsync linked
    to the previous backup is the same inode, so its hash is read from that
    index, never from the file. Proven by planting a wrong hash there: it is
    carried over (and the full check then catches it, as it must)."""
    import hashlib
    import os

    prev, new = tmp_path / "2026-12-01_030000", tmp_path / "2026-12-02_030000"
    _tree(prev, "files", {"same.bin": b"unchanged", "changed.bin": b"old"})
    _index(prev, "files")
    planted = "f" * 64
    index = prev / "files.index"
    raw = index.read_bytes()
    real = hashlib.sha256(b"unchanged").hexdigest().encode()
    assert real in raw
    index.write_bytes(raw.replace(real, planted.encode()))
    (new / "files").mkdir(parents=True)
    os.link(prev / "files" / "same.bin", new / "files" / "same.bin")
    (new / "files" / "changed.bin").write_bytes(b"new")
    _index(new, "files", prev)
    recs = _records(new / "files.index")
    assert recs["files/same.bin"][0] == planted, "a linked file was read again"
    assert recs["files/changed.bin"][0] == hashlib.sha256(b"new").hexdigest()
    assert _verify(new, "files").returncode == 1


_STUB_RSYNC = """#!/bin/sh
printf '%s\\n' "$*" >> "$RSYNC_LOG"
for a in "$@"; do last2=$last1; last1=$a; done
mkdir -p "$last1" && cp -a "$last2". "$last1"
exit "${STUB_RSYNC_EXIT:-0}"
"""


def _backup_tree_run(tmp_path: Path, rsync_exit: int = 0, *, real_rsync: bool = False):
    """backup.sh's own step 2 (choose the previous backup, copy and index both
    trees) into a staging DEST, with rsync stubbed unless real_rsync."""
    src = (_SCRIPTS / "backup.sh").read_text(encoding="utf-8")
    section = src[src.index("# 2. Files + quarantine, against") : src.index("# 3. Valkey snapshot")]
    root = tmp_path / "root"
    dest = root / "backups" / ".partial-2026-12-05_030000"
    dest.mkdir(parents=True, exist_ok=True)
    env = {}
    if not real_rsync:
        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        (bindir / "rsync").write_text(_STUB_RSYNC)
        (bindir / "rsync").chmod(0o755)
        env = {
            "PATH": f"{bindir}:/usr/bin:/bin",
            "RSYNC_LOG": str(tmp_path / "rsync.log"),
            "STUB_RSYNC_EXIT": str(rsync_exit),
        }
    script = f'set -euo pipefail\nROOT="{root}"\nDEST="{dest}"\n. "{_TREE_LIB}"\n' + section + "echo REACHED\n"
    return root, dest, _bash(script, env=env)


def _complete_backup(root: Path, stamp: str, *, tree: bool) -> Path:
    b = root / "backups" / stamp
    _tree(b, "files", {"2026/09/a.bin": b"a"})
    (b / "quarantine").mkdir()
    if tree:
        _index(b, "files")
        _index(b, "quarantine")
    (b / "manifest.txt").write_text("x  db.sql\n")
    return b


def test_the_backup_links_against_the_newest_complete_tree_backup(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _tree(root / "data", "files", {"2026/09/a.bin": b"a", "b.bin": b"b"})
    _tree(root / "data", "quarantine", {"s/q.bin": b"q"})
    good = _complete_backup(root, "2026-12-01_030000", tree=True)
    _complete_backup(root, "2026-12-02_030000", tree=False)  # a tarball-era backup: nothing to link to
    unfinished = root / "backups" / "2026-12-03_030000"  # no manifest: never complete
    _tree(unfinished, "files", {"x": b"x"})
    _index(unfinished, "files")
    _root, dest, r = _backup_tree_run(tmp_path)
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    log = (tmp_path / "rsync.log").read_text()
    assert f"--link-dest={good}/files " in log and f"--link-dest={good}/quarantine " in log, log
    # rsync's default compares mtimes in whole seconds, and linked a same-size
    # rewrite within the second to the old bytes (test_two_real_nights_...).
    assert all("--modify-window=-1" in line for line in log.splitlines()), log
    assert _verify(dest, "files").returncode == 0 and _verify(dest, "quarantine").returncode == 0


def test_the_first_tree_backup_copies_in_full(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _tree(root / "data", "files", {"a.bin": b"a"})
    (root / "data" / "quarantine").mkdir(parents=True)
    _complete_backup(root, "2026-12-02_030000", tree=False)
    _root, _dest, r = _backup_tree_run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "--link-dest" not in (tmp_path / "rsync.log").read_text()
    assert "in full" in r.stdout


def test_a_file_vanishing_mid_copy_warns_and_any_other_rsync_error_is_fatal(tmp_path: Path) -> None:
    """rsync's 24 is tar's old exit 1 - the expiry cron deleted a file during the
    copy, which is complete for everything that still exists."""
    for exit_code, ok in ((24, True), (23, False)):
        case = tmp_path / str(exit_code)
        _tree(case / "root" / "data", "files", {"a.bin": b"a"})
        (case / "root" / "data" / "quarantine").mkdir(parents=True)
        _root, dest, r = _backup_tree_run(case, exit_code)
        if ok:
            assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
            assert "rsync exit 24" in (dest / "warnings.txt").read_text()
        else:
            assert r.returncode == 23 and "REACHED" not in r.stdout
            assert "rsync failed on data/files" in r.stderr


def test_two_real_nights_share_the_unchanged_bytes(tmp_path: Path) -> None:
    import shutil

    if not shutil.which("rsync"):
        pytest.skip("rsync is not installed here (CI's runner has it)")
    root = tmp_path / "root"
    _tree(root / "data", "files", {"same.bin": b"same", "changes.bin": b"v1", "sp ace.bin": b"s"})
    (root / "data" / "quarantine").mkdir(parents=True)
    _root, first, r = _backup_tree_run(tmp_path, real_rsync=True)
    assert r.returncode == 0, r.stderr
    night1 = first.rename(root / "backups" / "2026-12-04_030000")
    (night1 / "manifest.txt").write_text("x  db.sql\n")
    (root / "data" / "files" / "changes.bin").write_bytes(b"v2")
    _root, night2, r = _backup_tree_run(tmp_path, real_rsync=True)
    assert r.returncode == 0, r.stderr
    assert (night2 / "files" / "same.bin").stat().st_ino == (night1 / "files" / "same.bin").stat().st_ino
    assert (night2 / "files" / "changes.bin").read_bytes() == b"v2"
    assert (night1 / "files" / "changes.bin").read_bytes() == b"v1"
    assert _verify(night2, "files").returncode == 0 and _verify(night1, "files").returncode == 0


def _save_run(tmp_path: Path, replies: list[str]):
    """backup.sh's own step 3 with `docker` answering SAVE from `replies`."""
    src = (_SCRIPTS / "backup.sh").read_text(encoding="utf-8")
    section = src[src.index("# 3. Valkey snapshot") : src.index("# 4. Manifest")]
    (tmp_path / "replies").write_text("".join(f"{r}\n" for r in replies))
    script = (
        "set -euo pipefail\n"
        f'DEST="{tmp_path}"\nCOUNT="{tmp_path}/count"\necho 0 > "$COUNT"\n'
        "sleep() { :; }\n"
        "docker() {\n"
        '  case "$*" in\n'
        # A file, not a variable: SAVE runs inside a command substitution.
        f'    *"redis-cli SAVE"*) n=$(($(cat "$COUNT") + 1)); echo "$n" > "$COUNT"; sed -n "${{n}}p" "{tmp_path}/replies"; printf "\\r" ;;\n'
        '    "compose ps -q redis") echo cid ;;\n'
        "    cp*) echo COPIED ;;\n"
        "  esac\n"
        "}\n" + section
    )
    return _bash(script)


def test_the_backup_reads_valkeys_save_reply(tmp_path: Path) -> None:
    """redis-cli exits 0 on an error reply, so `SAVE > /dev/null` copied the
    previous dump.rdb as tonight's whenever Valkey refused."""
    ok = _save_run(tmp_path, ["OK"])
    assert ok.returncode == 0 and "COPIED" in ok.stdout, ok.stderr
    refused = _save_run(tmp_path, ["LOADING Valkey is loading the dataset in memory"])
    assert refused.returncode == 1 and "COPIED" not in refused.stdout
    assert "LOADING" in refused.stderr


def test_the_backup_waits_out_an_automatic_bgsave(tmp_path: Path) -> None:
    busy = "ERR Background save already in progress"
    r = _save_run(tmp_path, [busy, busy, "OK"])
    assert r.returncode == 0 and "COPIED" in r.stdout, r.stderr
    r = _save_run(tmp_path, [busy] * 60)
    assert r.returncode == 1 and "COPIED" not in r.stdout


def _tree_backup(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, Path, dict[str, str]]:
    root, backup, env = _restore_fixture(tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"REDIS0012"})
    _tree(backup, "files", files)
    _tree(backup, "quarantine", {"s/q.bin": b"q"})
    _index(backup, "files")
    _index(backup, "quarantine")
    _manifest(backup)
    return root, backup, env


def test_a_tree_backup_restores_its_trees(tmp_path: Path) -> None:
    root, backup, env = _tree_backup(tmp_path, {"2026/09/a.bin": b"restored\n", "sp ace.bin": b"s"})
    r = _run_restore(root, backup, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (root / "data" / "files" / "sentinel.bin").exists()
    assert (root / "data" / "files" / "2026" / "09" / "a.bin").read_text() == "restored\n"
    assert (root / "data" / "quarantine" / "s" / "q.bin").read_bytes() == b"q"
    copied = root / "data" / "files" / "sp ace.bin"
    assert copied.stat().st_ino != (backup / "files" / "sp ace.bin").stat().st_ino, (
        "a link would let the app change the backup"
    )


def test_a_tree_that_does_not_match_its_index_changes_nothing(tmp_path: Path) -> None:
    root, backup, env = _tree_backup(tmp_path, {"a.bin": b"a"})
    (backup / "files" / "a.bin").write_bytes(b"bit rot")
    r = _run_restore(root, backup, env)
    assert r.returncode == 2, r.stdout + r.stderr
    assert Path(env["DOCKER_LOG"]).read_text() == "", "nothing may run before the trees are checked"
    assert (root / "data" / "files" / "sentinel.bin").exists()


def test_restore_stops_before_the_drop_when_the_database_never_becomes_ready(tmp_path: Path) -> None:
    """The old loop gave SELECT 1 thirty tries and then ran DROP and the import
    regardless (I1-10)."""
    root, backup, env = _restore_fixture(
        tmp_path, {"db.sql": b"-- dump\n", "redis.rdb": b"REDIS0012", "KIND": b"kind=pre-update\n"}
    )
    r = _run_restore(root, backup, {**env, "STUB_DB_NEVER_READY": "1"})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "did not become ready" in r.stderr
    log = Path(env["DOCKER_LOG"]).read_text()
    assert "healthcheck.sh --connect --innodb_initialized" in log
    assert "DROP DATABASE" not in log and "compose up -d\n" not in log


def _drill_artifacts(backup: Path):
    src = (_SCRIPTS / "restore_drill_e2e.sh").read_text(encoding="utf-8")
    section = src[src.index('log "verifying artifacts ..."') : src.index("# --- load secrets/config from .env")]
    script = (
        "set -euo pipefail\n"
        'log() { echo "[drill] $*"; }\n'
        'fail() { echo "[drill] FAIL: $*" >&2; exit 1; }\n'
        f'. "{_TREE_LIB}"\nBACKUP="{backup}"\n' + section + "echo ARTIFACTS_OK\n"
    )
    return _bash(script)


def _drill_backup(tmp_path: Path, tables: int) -> Path:
    b = tmp_path / f"backup-{tables}"
    _tree(b, "files", {"a.bin": b"a"})
    _tree(b, "quarantine", {"q.bin": b"q"})
    _index(b, "files")
    _index(b, "quarantine")
    (b / "db.sql").write_text("-- MariaDB dump\n" + "".join(f"CREATE TABLE `t{i}` (id int);\n" for i in range(tables)))
    (b / "redis.rdb").write_bytes(b"VALKEY081")
    _manifest(b)
    return b


def test_the_drill_fails_a_dump_that_declares_no_table(tmp_path: Path) -> None:
    """`grep -c` prints 0 AND exits 1 on no match, so `|| echo 0` made it "0\\n0",
    the -lt test errored and the if took the PASS branch (I1-06)."""
    r = _drill_artifacts(_drill_backup(tmp_path, 0))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "declares only 0 tables" in r.stderr
    assert "integer expected" not in r.stderr
    r = _drill_artifacts(_drill_backup(tmp_path, 3))
    assert r.returncode == 1 and "declares only 3 tables" in r.stderr
    r = _drill_artifacts(_drill_backup(tmp_path, 6))
    assert r.returncode == 0 and "ARTIFACTS_OK" in r.stdout, r.stderr


def test_the_drill_checks_a_tree_backup_against_its_indexes(tmp_path: Path) -> None:
    b = _drill_backup(tmp_path, 6)
    (b / "quarantine" / "q.bin").write_bytes(b"changed")
    r = _drill_artifacts(b)
    assert r.returncode == 1, r.stdout
    assert "FAIL: quarantine/ matches quarantine.index" in r.stderr
    assert "PASS: files/ matches files.index" in r.stdout


def test_the_drill_builds_its_workspace_on_disk_not_in_tmp(tmp_path: Path) -> None:
    """/tmp on the reference host is a 7.8 GB tmpfs; the workspace holds a
    datadir and a copy of every file."""
    src = (_SCRIPTS / "restore_drill_e2e.sh").read_text(encoding="utf-8")
    start = src.index('DRILL_WORKDIR="${DRILL_WORKDIR:-')
    end = src.index("\n", src.index('WORKSPACE="$(mktemp -d')) + 1
    root = tmp_path / "root"
    (root / "backups").mkdir(parents=True)
    script = f'set -euo pipefail\nROOT="{root}"\n' + src[start:end] + 'echo "$WORKSPACE"\n'
    r = _bash(script, env={"TMPDIR": str(tmp_path / "tmp")})
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()).parent == root / "backups"
    elsewhere = tmp_path / "scratch-disk"
    r = _bash(script, env={"DRILL_WORKDIR": str(elsewhere)})
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()).parent == elsewhere


# --- audit 2026-12 (I1-14): the dev frontend lacked a config file its configs extend ---


def test_the_dev_frontend_mounts_every_file_its_tsconfigs_reach() -> None:
    """tsconfig.app.json and tsconfig.node.json `extends` ./tsconfig.base.json
    (v2.35.0), and the overlay mounted neither it nor vitest.config.ts, which
    tsconfig.node.json includes. Followed generically from every mounted
    tsconfig - extends, references and includes - so the next file a config
    starts to name is caught too."""
    volumes = _dev_services()["frontend"]["volumes"]
    mounts = {v.split(":")[1]: _ROOT / v.split(":")[0] for v in volumes}
    assert "/app/tsconfig.json" in mounts, "vacuity guard: the overlay no longer mounts the root tsconfig"
    todo = [p for p in mounts if re.fullmatch(r"/app/tsconfig[\w.]*\.json", p)]
    seen: set[str] = set()
    while todo:
        target = todo.pop()
        if target in seen:
            continue
        seen.add(target)
        assert target in mounts, f"{target} is named by a mounted tsconfig and not mounted"
        text = mounts[target].read_text(encoding="utf-8")
        named = re.findall(r'"(?:extends|path)"\s*:\s*"([^"]+)"', text)
        todo += [f"/app/{Path(n).as_posix().removeprefix('./')}" for n in named]
        include = re.search(r'"include"\s*:\s*\[([^\]]*)\]', text)
        for pattern in re.findall(r'"([^"]+)"', include.group(1)) if include else []:
            first = pattern.split("/")[0]
            assert f"/app/{first}" in mounts, f"{target} includes {pattern}; /app/{first} is not mounted"
    assert {"/app/tsconfig.base.json", "/app/tsconfig.app.json", "/app/tsconfig.node.json"} <= seen


def test_the_dev_frontend_healthcheck_avoids_busybox_localhost() -> None:
    """Vite listens on 0.0.0.0 and busybox wget resolves `localhost` to ::1
    first - the trap docker/frontend/Dockerfile records for nginx."""
    test = _dev_services()["frontend"]["healthcheck"]["test"]
    url = next(a for a in test if a.startswith("http://"))
    assert url.startswith("http://127.0.0.1:"), url
