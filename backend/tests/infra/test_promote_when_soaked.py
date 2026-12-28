"""The testing host asks for the promotion of the pre-release it has soaked.

A `v*` tag is a pre-release until `promote-release.yml` promotes it, 48 h after
a testing host started running it. That run was started by hand, with the
install time typed in - and on 2026-12-13 three releases in a row (v2.37.0 to
v2.37.2) were still pre-releases because nobody had. `scripts/promote_when_soaked.sh`
runs hourly on the testing host (scripts/release/fileheron-promote.timer) and
starts the run itself, once the host has the evidence the promotion rests on.

The real script, run under bash with stand-in `docker` and `gh` on PATH.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "promote_when_soaked.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "promote-release.yml"

_STUB_DOCKER = r"""#!/bin/sh
echo "docker $*" >> "$CALLS"
case "$*" in
  "compose ps -q backend") [ -n "${STUB_NO_BACKEND:-}" ] || echo cid-backend ;;
  "compose ps -q") printf 'cid-backend\ncid-worker\n' ;;
  *"image.version"*) echo "${STUB_TAG-v2.38.0}" ;;
  *"{{.Created}}"*) echo "$STUB_CREATED" ;;
  *"compose ps -a"*) printf '%s\n' "${STUB_PS-backend state=running health=healthy
worker state=running health=healthy
tusd state=running health=}" ;;
  *"RestartCount"*) printf '%s\n' "${STUB_RESTARTS-/fileheron-backend 0
/fileheron-worker 0}" ;;
  *"compose exec"*"error_log"*) [ -z "${STUB_DB_DOWN:-}" ] || exit 1; echo "${STUB_ERRORS-0}" ;;
esac
"""

_STUB_GH = r"""#!/bin/sh
echo "gh $*" >> "$CALLS"
env > "$GH_ENV"
case "$1 $2" in
  "auth token") [ -z "${STUB_GH_LOGGED_OUT:-}" ] || exit 1; echo token ;;
  "release view")
    [ -z "${STUB_GH_DOWN:-}" ] || { echo "error connecting to api.github.com" >&2; exit 1; }
    echo "${STUB_RELEASE-false true}" ;;
  "workflow run")
    [ -z "${STUB_DISPATCH_REFUSED:-}" ] || { echo "HTTP 403: Resource not accessible" >&2; exit 1; }
    echo "$*" >> "$DISPATCHES" ;;
esac
"""


def _created(hours_ago: float) -> str:
    """A container's `.Created` as Docker prints it: UTC, nanoseconds."""
    when = datetime.now(UTC) - timedelta(hours=hours_ago)
    return when.strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"


@pytest.fixture
def host(tmp_path: Path):
    """A stand-in testing host: a checkout holding the real script and a .env,
    `docker` and `gh` that answer as the stubs above."""
    root = tmp_path / "fileHeron"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / SCRIPT.name)
    (root / ".env").write_text(
        "DB_USER=fileheron_app\nDB_PASSWORD=db-pass-not-for-gh\nDB_NAME=fileheron\nJWT_SECRET=jwt-not-for-gh\n",
        encoding="utf-8",
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("docker", _STUB_DOCKER), ("gh", _STUB_GH)):
        (bindir / name).write_text(body, encoding="utf-8")
        (bindir / name).chmod(0o755)
    env = {
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "STATE_DIRECTORY": str(tmp_path / "state"),
        "PROMOTE_REPO": "acme/fileheron",
        "CALLS": str(tmp_path / "calls.log"),
        "DISPATCHES": str(tmp_path / "dispatches.log"),
        "GH_ENV": str(tmp_path / "gh-env.log"),
        "STUB_CREATED": _created(49),
    }
    return root, env, tmp_path


def _run(host, *args: str, **overrides: str):
    root, env, _ = host
    bash = shutil.which("bash")
    assert bash
    return subprocess.run(  # noqa: S603 - this repo's own script, stub docker and gh on PATH
        [bash, str(root / "scripts" / SCRIPT.name), *args],
        capture_output=True,
        text=True,
        timeout=30,
        env=env | overrides,
        check=False,
    )


def _dispatches(host) -> list[str]:
    log = host[2] / "dispatches.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _state(host) -> set[str]:
    state = host[2] / "state"
    return {p.name for p in state.iterdir()} if state.exists() else set()


# --- it asks, once, with what the workflow wants ---------------------------------


def test_a_soaked_healthy_pre_release_is_asked_for_once(host) -> None:
    created = _created(49)
    r = _run(host, STUB_CREATED=created)
    assert r.returncode == 0, r.stdout + r.stderr
    (asked,) = _dispatches(host)
    assert asked.startswith("workflow run promote-release.yml --repo acme/fileheron -f tag=v2.38.0 -f installed_at=")
    installed_at = asked.rsplit("installed_at=", 1)[1]
    # The workflow's OWN pattern for the input, read from the workflow.
    pattern = re.search(r"\$INSTALLED_AT =~ (\S+) \]\]", WORKFLOW.read_text(encoding="utf-8"))
    assert pattern, "vacuity guard: promote-release.yml no longer checks installed_at this way"
    assert re.fullmatch(pattern.group(1).strip("^$"), installed_at), installed_at
    # The container's creation time, to the second: what "running it since" means.
    assert installed_at == created[:19] + "Z"
    assert "asked GitHub to promote v2.38.0" in r.stdout

    # An hour later the release is still a pre-release (the run takes minutes,
    # GitHub's answer lags): it must not start a second run on top of the first.
    again = _run(host, STUB_CREATED=created)
    assert again.returncode == 0 and "asking again after" in again.stdout
    assert len(_dispatches(host)) == 1


@pytest.mark.parametrize("hours", [0.1, 47, 48.02])
def test_before_the_soak_is_over_it_waits(host, hours: float) -> None:
    """48 h and one minute still waits: the workflow reads its own clock later
    and must not find 47 h 59 min."""
    r = _run(host, STUB_CREATED=_created(hours))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "waiting" in r.stdout
    assert _dispatches(host) == [] and _state(host) == set()


def test_the_soak_floor_is_the_workflows() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert '"$ran" -lt $((48 * 3600))' in workflow, "vacuity guard: the workflow's soak moved"
    script = SCRIPT.read_text(encoding="utf-8")
    assert 'SOAK_HOURS="${PROMOTE_SOAK_HOURS:-48}"' in script
    assert '"$SOAK_HOURS" -lt 48' in script


@pytest.mark.parametrize(("hours", "outcome"), [("24", "held"), ("soon", "held"), ("72", "waits")])
def test_a_host_may_ask_for_a_longer_soak_never_a_shorter_one(host, hours: str, outcome: str) -> None:
    r = _run(host, PROMOTE_SOAK_HOURS=hours)
    assert _dispatches(host) == []
    if outcome == "held":
        assert r.returncode == 1 and "48 or more" in r.stderr
    else:
        assert r.returncode == 0 and "the soak is 72 h - waiting" in r.stdout


@pytest.mark.parametrize("release", ["false false", "true true", "true false"])
def test_a_release_that_is_not_a_pre_release_is_left_alone(host, release: str) -> None:
    r = _run(host, STUB_RELEASE=release)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "not a pre-release" in r.stdout and _dispatches(host) == []


@pytest.mark.parametrize("tag", ["", "0.0.0-dev", "latest", "v2.38.0-rc1"])
def test_a_build_that_is_not_a_release_asks_github_nothing(host, tag: str) -> None:
    r = _run(host, STUB_TAG=tag)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "not a release" in r.stdout
    assert "gh " not in (host[2] / "calls.log").read_text(encoding="utf-8")


def test_a_stopped_stack_is_not_this_scripts_alarm(host) -> None:
    r = _run(host, STUB_NO_BACKEND="1")
    assert r.returncode == 0 and "no backend container" in r.stdout
    assert _dispatches(host) == []


# --- it holds a release back, and says so once -------------------------------------


@pytest.mark.parametrize(
    ("trouble", "says"),
    [
        ({"STUB_PS": "backend state=running health=healthy\nworker state=running health=unhealthy"}, "worker"),
        ({"STUB_PS": "backend state=running health=healthy\nclamav state=exited health="}, "clamav"),
        ({"STUB_RESTARTS": "/fileheron-backend 0\n/fileheron-worker 4"}, "fileheron-worker (4x)"),
        ({"STUB_ERRORS": "3"}, "3 server error(s) or failed task(s)"),
        ({"STUB_DB_DOWN": "1"}, "could not be read"),
        ({"STUB_ERRORS": "ERROR 1045"}, "could not be read"),
        ({"STUB_DISPATCH_REFUSED": "1"}, "GitHub refused"),
    ],
)
def test_trouble_holds_the_release_back_and_fails_the_unit_once(host, trouble: dict[str, str], says: str) -> None:
    first = _run(host, **trouble)
    assert first.returncode == 1, first.stdout + first.stderr
    assert "HELD" in first.stderr and says in first.stderr
    # Told once: the unit's OnFailure= mails on every failure, and this runs hourly.
    second = _run(host, **trouble)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "still held" in second.stdout and says in second.stdout
    assert _dispatches(host) == []


def test_a_hold_says_how_to_promote_by_hand(host) -> None:
    r = _run(host, STUB_ERRORS="1", STUB_CREATED=_created(60))
    assert "gh workflow run promote-release.yml --repo acme/fileheron -f tag=v2.38.0 -f installed_at=" in r.stderr


def test_a_new_reason_is_a_new_report_and_trouble_gone_is_asked_for(host) -> None:
    assert _run(host, STUB_ERRORS="2").returncode == 1
    assert _run(host, STUB_ERRORS="2").returncode == 0
    other = _run(host, STUB_RESTARTS="/fileheron-backend 1")
    assert other.returncode == 1 and "fileheron-backend (1x)" in other.stderr
    # A hold is not for ever: with the trouble gone the release is asked for.
    clean = _run(host)
    assert clean.returncode == 0 and len(_dispatches(host)) == 1
    assert "held" not in _state(host)


def test_github_out_of_reach_is_tried_again_without_an_alert(host) -> None:
    r = _run(host, STUB_GH_DOWN="1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == (
        "[promote] could not read the release v2.38.0 of acme/fileheron"
        " (error connecting to api.github.com) - trying again next time\n"
    )
    assert _dispatches(host) == [] and _state(host) == set()


def test_a_host_that_cannot_ask_says_so_once(host) -> None:
    r = _run(host, STUB_GH_LOGGED_OUT="1")
    assert r.returncode == 1 and "gh is not logged in" in r.stderr
    assert _run(host, STUB_GH_LOGGED_OUT="1").returncode == 0

    # No gh at all. Not "the stub removed from a PATH that still has /usr/bin":
    # a machine with gh installed (GitHub's runners) then finds the real one, and
    # the script rightly says "not logged in". A PATH of exactly what the script
    # needs, and no gh.
    _root, env, tmp = host
    tools = tmp / "tools"
    tools.mkdir()
    for name in (
        "dirname",
        "grep",
        "tail",
        "cut",
        "sed",
        "id",
        "date",
        "cat",
        "mkdir",
        "rm",
        "awk",
        "xargs",
        "tr",
        "head",
    ):
        found = shutil.which(name)
        assert found, f"the test host has no {name}"
        (tools / name).symlink_to(found)
    (tools / "docker").symlink_to(tmp / "bin" / "docker")
    (tmp / "state" / "held").unlink()
    r = _run(host, PATH=str(tools))
    assert r.returncode == 1 and "gh is not installed" in r.stderr, r.stdout + r.stderr


# --- asking again, and giving up ---------------------------------------------------


def _asked(host, hours_ago: float, count: int, tag: str = "v2.38.0") -> None:
    state = host[2] / "state"
    state.mkdir(exist_ok=True)
    (state / "asked").write_text(f"{tag} {int(time.time() - hours_ago * 3600)} {count}\n", encoding="utf-8")


def test_a_run_that_did_not_promote_is_asked_for_again_after_six_hours(host) -> None:
    _asked(host, hours_ago=5, count=1)
    assert _run(host).returncode == 0 and _dispatches(host) == []
    _asked(host, hours_ago=7, count=1)
    assert _run(host).returncode == 0 and len(_dispatches(host)) == 1
    assert (host[2] / "state" / "asked").read_text(encoding="utf-8").split()[2] == "2"


def test_after_three_requests_it_stops_asking_and_says_so(host) -> None:
    _asked(host, hours_ago=7, count=3)
    r = _run(host)
    assert r.returncode == 1 and "asked 3 times" in r.stderr and "gh run list" in r.stderr
    assert _dispatches(host) == []


def test_what_was_asked_for_another_release_does_not_count(host) -> None:
    _asked(host, hours_ago=1, count=3, tag="v2.37.2")
    assert _run(host).returncode == 0 and len(_dispatches(host)) == 1


def test_a_promoted_release_clears_what_was_remembered(host) -> None:
    assert _run(host).returncode == 0
    assert "asked" in _state(host)
    r = _run(host, STUB_RELEASE="false false")
    assert r.returncode == 0 and _state(host) == set()


# --- --dry-run, and what gh gets to see ---------------------------------------------


@pytest.mark.parametrize(
    ("trouble", "says"), [({}, "would ask: gh workflow run"), ({"STUB_ERRORS": "5"}, "would hold")]
)
def test_a_dry_run_asks_for_nothing_and_remembers_nothing(host, trouble: dict[str, str], says: str) -> None:
    r = _run(host, "--dry-run", **trouble)
    assert r.returncode == 0, r.stdout + r.stderr
    assert says in r.stdout
    assert _dispatches(host) == [] and _state(host) == set()


def test_an_unknown_argument_is_refused(host) -> None:
    r = _run(host, "--force")
    assert r.returncode == 2 and "usage" in r.stderr and _dispatches(host) == []


def test_gh_never_sees_the_instances_secrets(host) -> None:
    """The script reads the three database values it needs out of .env; sourcing
    the file would put JWT_SECRET and every password into `gh`'s environment."""
    assert _run(host).returncode == 0
    seen = (host[2] / "gh-env.log").read_text(encoding="utf-8")
    assert "jwt-not-for-gh" not in seen and "db-pass-not-for-gh" not in seen
    assert "MYSQL_PWD" not in seen


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/acme/file.heron.git",
        "https://github.com/acme/file.heron",
        "git@github.com:acme/file.heron.git",
    ],
)
def test_the_repository_is_read_from_the_checkouts_origin(host, origin: str) -> None:
    root, env, _ = host
    git = shutil.which("git")
    assert git
    subprocess.run([git, "init", "-q", str(root)], check=True, capture_output=True)  # noqa: S603
    subprocess.run([git, "-C", str(root), "remote", "add", "origin", origin], check=True, capture_output=True)  # noqa: S603
    del env["PROMOTE_REPO"]
    assert _run(host).returncode == 0
    (asked,) = _dispatches(host)
    assert "--repo acme/file.heron " in asked


def test_without_a_github_origin_it_says_what_to_set(host) -> None:
    del host[1]["PROMOTE_REPO"]
    r = _run(host)
    assert r.returncode == 1 and "PROMOTE_REPO=owner/name" in r.stderr


# --- the units ---------------------------------------------------------------------


def test_the_unit_runs_the_script_and_alerts_from_the_unit_section() -> None:
    unit = (ROOT / "scripts" / "release" / "fileheron-promote.service").read_text(encoding="utf-8")
    body = "\n".join(ln for ln in unit.splitlines() if not ln.startswith("#"))
    unit_section, service_section = body.split("[Service]")
    # systemd reads OnFailure= in [Unit] only (fileheron-backup.service says how that was learnt).
    assert "OnFailure=fileheron-alert-failure@%n.service" in unit_section
    # Installed ahead of the release that brings the script, the unit is skipped, not failed.
    assert "ConditionPathExists=@INSTALL_DIR@/scripts/promote_when_soaked.sh" in unit_section
    assert "ExecStart=@INSTALL_DIR@/scripts/promote_when_soaked.sh" in service_section
    # A template like the operator's units: no install path and no user name of
    # the host it was written on (it carried both).
    assert "User=@USER@" in service_section and "Group=@GROUP@" in service_section
    assert "/opt/" not in body
    assert "StateDirectory=fileheron-promote" in service_section
    timer = (ROOT / "scripts" / "release" / "fileheron-promote.timer").read_text(encoding="utf-8")
    assert "OnCalendar=hourly" in timer and "Persistent=true" in timer and "WantedBy=timers.target" in timer


def test_the_promotion_units_are_not_among_the_operators() -> None:
    """`scripts/ops/install-units.sh` installs the operator's units from
    scripts/ops/ (the guide used to copy that directory with a glob). A unit
    that promotes releases must not ride along onto every instance: it lives in
    scripts/release/."""
    assert not [p.name for p in (ROOT / "scripts" / "ops").iterdir() if "promote" in p.name]
    installer = (ROOT / "scripts" / "ops" / "install-units.sh").read_text(encoding="utf-8")
    assert '"$SCRIPT_DIR/fileheron-$unit"' in installer, "vacuity guard: the installer reads its units elsewhere"
    assert "promote" not in installer
    guide = (ROOT / "docs" / "operator-guide.md").read_text(encoding="utf-8")
    assert "sudo scripts/ops/install-units.sh" in guide, "vacuity guard: the guide installs the units another way"


def test_a_held_promotion_is_mailed_under_its_own_name() -> None:
    notify = (ROOT / "scripts" / "ops" / "notify_failure.sh").read_text(encoding="utf-8")
    start = notify.index('case "$UNIT" in')
    case = notify[start : notify.index("esac", start) + 4]
    bash = shutil.which("bash")
    assert bash
    for unit, code in [
        ("fileheron-promote.service", "PROMOTION_HELD"),
        ("fileheron-backup.service", "BACKUP_FAILED"),
        ("fileheron-restore-drill.service", "RESTORE_DRILL_FAILED"),
        ("something-else.service", "OPS_UNIT_FAILED"),
    ]:
        r = subprocess.run(  # noqa: S603 - this repo's own script text
            [bash, "-c", f'UNIT="{unit}"\n{case}\necho "$CODE"'], capture_output=True, text=True, timeout=10, check=True
        )
        assert r.stdout.strip() == code, (unit, r.stdout)
