"""The self-update mechanism - the mandated deploy path - had no tests at all.

tests-9: `docker/updater-shim/shim.sh` and `docker/updater-executor/run.py` sit
outside both the backend package and the frontend workspace, so neither pytest
nor vitest ever looked at them, and CI had no gate on either. They are the code
that replaces every other piece of code on the host; a defect there strands an
instance on a broken version with no in-app way forward.

The executor is plain Python with no third-party imports, so it can be loaded
straight from the file and exercised against a temp directory. That covers the
state-file and .env bookkeeping - which is where the three defects below were:

flow-selfupdate-8  the executor rewrote the whole state file with `write_text`
                   on EVERY log line. The backend polls that file about once a
                   second during an update, so it regularly read a truncated
                   file mid-write.
flow-selfupdate-9  the shim's `mktemp` created its temp file in the container's
                   /tmp and `mv`'d it onto the /state bind mount - a
                   cross-device move, which is copy-then-unlink, not a rename.
flow-selfupdate-10 `rollback_target.json` was written only on update, so after
                   rolling B->A the file still said "roll back to A" - the SPA
                   offered to redeploy the version already running, and B, the
                   version just fled, was recorded nowhere.

From the 2026-07-30 audit.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXECUTOR = ROOT / "docker" / "updater-executor" / "run.py"
SHIM = ROOT / "docker" / "updater-shim" / "shim.sh"


# The `executor` fixture (run.py loaded against a temp state dir + workspace)
# lives in tests/infra/conftest.py, shared with the backup and infra-sync tests.


# --- flow-selfupdate-8 -------------------------------------------------------


def test_a_state_write_is_atomic(executor):
    """A reader must see one complete version of the file or the other, never a
    truncated one. The proof is that a replacement lands via os.replace on a
    sibling temp file rather than truncating the target."""
    executor.STATE_FILE.write_text(json.dumps({"status": "queued"}))
    executor.write_job_field(status="pulling")
    assert json.loads(executor.STATE_FILE.read_text())["status"] == "pulling"

    src = Path(EXECUTOR).read_text(encoding="utf-8")
    body = src[src.index("def _replace_file") : src.index("def _write_state_text")]
    assert "os.replace(" in body, "the state file is still truncated in place"
    assert "tempfile.mkstemp(dir=str(path.parent)" in body, (
        "the temp file must be a sibling: /state is a bind mount and os.replace across filesystems raises"
    )


def test_every_log_line_keeps_the_file_parseable(executor):
    """The rewrite happens per log line, which is exactly when a poller reads
    it. After a burst, the file must still be valid JSON with the tail intact."""
    executor.STATE_FILE.write_text(json.dumps({"status": "running"}))
    for i in range(50):
        executor.log_line(f"step {i}")
    data = json.loads(executor.STATE_FILE.read_text())
    assert data["status"] == "running"
    assert len(data["log_tail"]) == 50
    assert "step 49" in data["log_tail"][-1]


def test_the_log_tail_stays_bounded(executor):
    """It is read into an admin page and into the state file on every line."""
    executor.STATE_FILE.write_text(json.dumps({"status": "running"}))
    for i in range(300):
        executor.log_line(f"line {i}")
    assert len(json.loads(executor.STATE_FILE.read_text())["log_tail"]) == 200


def test_the_state_file_stays_readable_by_the_backend(executor):
    """The backend runs as uid 1000 and the executor as root; a 0600 file
    breaks _read_state on every poll thereafter."""
    executor.STATE_FILE.write_text(json.dumps({"status": "queued"}))
    executor.write_job_field(status="pulling")
    assert executor.STATE_FILE.stat().st_mode & 0o777 == 0o644


def test_no_temp_file_is_left_behind(executor):
    executor.STATE_FILE.write_text(json.dumps({"status": "queued"}))
    executor.write_job_field(status="pulling")
    leftovers = [
        p.name for p in executor.STATE_FILE.parent.iterdir() if p.name.startswith(".") and p.name.endswith(".tmp")
    ]
    assert not leftovers, leftovers


# --- flow-selfupdate-10 ------------------------------------------------------


def test_the_rollback_target_is_written_atomically_too(executor):
    executor._write_rollback_file("v2.4.0", "202607300001")
    data = json.loads(executor.ROLLBACK_FILE.read_text())
    assert data == {"tag": "v2.4.0", "alembic_head": "202607300001"}
    assert executor.ROLLBACK_FILE.stat().st_mode & 0o777 == 0o644


def test_a_rollback_updates_the_target_rather_than_leaving_it_stale():
    """After rolling B->A the file used to still say "roll back to A": the SPA
    offered to redeploy the version already running, and B - the version just
    fled - was recorded nowhere."""
    src = EXECUTOR.read_text(encoding="utf-8")
    idx = src.index("rollback target recorded")
    window = src[max(0, idx - 900) : idx]
    assert 'action == "update"' not in window, "the rollback target is still only written on update"
    assert "previous_tag != target_tag" in window


def test_a_no_op_redeploy_does_not_rewrite_the_target():
    """Re-applying the tag already running must leave the rollback target
    pointing somewhere useful, not at itself."""
    src = EXECUTOR.read_text(encoding="utf-8")
    idx = src.index("rollback target recorded")
    window = src[max(0, idx - 900) : idx]
    assert "previous_tag != target_tag" in window


# --- the .env bookkeeping ----------------------------------------------------


def test_the_tag_is_replaced_not_duplicated(executor):
    executor.ENV_FILE.write_text("FH_TAG=v2.4.0\nDB_PASSWORD=secret\n")
    executor.write_current_tag("v2.5.0")
    text = executor.ENV_FILE.read_text()
    assert text.count("FH_TAG=") == 1
    assert "FH_TAG=v2.5.0" in text
    assert "DB_PASSWORD=secret" in text, "the rest of .env must survive"


def test_a_missing_tag_line_is_appended(executor):
    executor.ENV_FILE.write_text("DB_PASSWORD=secret\n")
    executor.write_current_tag("v2.5.0")
    assert "FH_TAG=v2.5.0" in executor.ENV_FILE.read_text()


def test_reading_the_tag_back_round_trips(executor):
    executor.ENV_FILE.write_text("DB_PASSWORD=secret\n")
    executor.write_current_tag("v2.5.0")
    assert executor.read_current_tag() == "v2.5.0"


def test_an_absent_env_file_reads_as_latest(executor):
    assert executor.read_current_tag() == "latest"


# --- flow-selfupdate-9 -------------------------------------------------------


def test_the_shim_creates_its_temp_files_on_the_state_filesystem():
    """`mktemp` with no argument uses the container's /tmp; /state is a bind
    mount, so the subsequent `mv` was a cross-device copy, not a rename."""
    src = SHIM.read_text(encoding="utf-8")
    bare = re.findall(r"\$\(mktemp\)", src)
    assert not bare, f"{len(bare)} bare mktemp calls still write to /tmp"
    assert 'tmp="$STATE_DIR/.state.' in _shim_fn("write_state")


def test_the_shims_state_file_is_readable_by_the_backend_from_its_creation(tmp_path):
    """A window where the file is 0600 and visible breaks the backend's read
    (uid 1000), whatever umask the shim runs under."""
    r, state, _victim = _shim_fail_job(tmp_path, umask="077")
    assert r.stdout.splitlines()[-1] == "WROTE", r.stderr
    assert json.loads(state.read_text())["status"] == "failed"
    assert state.stat().st_mode & 0o777 == 0o644
    assert not list(state.parent.glob(".state.*")), "a temp file was left behind"


def test_the_shim_marks_an_interrupted_job_failed_on_startup():
    """Control for the file's other job: after a shim restart the safer
    assumption is "the executor was killed", not "it is still running"."""
    src = SHIM.read_text(encoding="utf-8")
    assert "shim restarted mid-job" in src


# --- the services the executor recreates -------------------------------------


def test_the_shim_is_deliberately_not_recreated():
    """The perpetual shim never updates itself - the architectural decision that
    keeps a broken update from taking the updater with it. A shim change
    therefore needs a host step, which is worth failing a test over if the list
    ever changes silently."""
    src = EXECUTOR.read_text(encoding="utf-8")
    import ast

    m = re.search(r"^SERVICES = (\[[^\]]*\])", src, re.M)
    assert m
    assert "updater-shim" not in m.group(1)
    assert {"backend", "worker", "frontend"} == set(ast.literal_eval(m.group(1)))


# --- audit #2: the stuck detector and the rollback head ---------------------


def test_the_stuck_detector_can_parse_the_timestamps_the_updater_writes():
    """busybox `date -d` answers "invalid date" for every ISO 8601 value with a
    `T` - which is every value the shim and the executor write. `started_epoch`
    was therefore 0 on every poll and the branch below it never executed once.

    A job interrupted while `claiming` (host reboot during the executor image
    pull) then stayed in-flight permanently: Update and Rollback both returned
    409 UPDATE_IN_PROGRESS, and the only recovery was hand-deleting a JSON file
    under data/updater/ that no document mentions.
    """
    src = SHIM.read_text()
    assert 'date -D "%Y-%m-%dT%H:%M:%S"' in src, "the detector parses with bare `date -d`, which busybox cannot do"
    assert "started_clean=${started_raw%%.*}" in src, (
        "fractional seconds are not stripped; `alembic`-style isoformat() timestamps carry microseconds"
    )


def test_the_startup_sweep_covers_the_claiming_state():
    """The shim sets `claiming` and then blocks pulling the executor image -
    the widest window for an interruption, and the one state the sweep skipped."""
    src = SHIM.read_text()
    sweep = src.split("while true; do")[0]
    assert '"$status" = "claiming"' in sweep


def test_the_alembic_head_capture_is_retried():
    """It runs during the drain, when the box is busiest. One slow
    `alembic current` used to lose the head silently."""
    src = EXECUTOR.read_text()
    body = src.split("def capture_alembic_head")[1].split("\ndef ")[0]
    assert "for attempt in" in body
    assert "timeout=60" in body


def test_the_status_endpoint_says_whether_a_rollback_is_safe():
    """Rollback was offered as a one-click control with no way for the admin to
    know the stamp would be skipped. If the release carried a migration, the old
    image's boot-time `alembic upgrade head` dies with "Can't locate revision",
    the backend crash-loops, and the SPA has no backend left to recover from."""
    src = (ROOT / "backend" / "app" / "services" / "release_apply.py").read_text()
    assert '"rollback_alembic_head_known"' in src

    spa = (ROOT / "frontend" / "src" / "views" / "AdminSystem.vue").read_text()
    assert "rollback_alembic_head_known === false" in spa, "the SPA offers the control without surfacing the risk"


# --- validation inside the privileged boundary ------------------------------
#
# The executor runs as root with the host docker socket AND the host workspace
# mounted, and everything it acts on comes from /state, which the backend
# container can write. Until now the ONLY validation anywhere was the shim's,
# and it had two holes: `grep -Eq '^...$'` is line-oriented, and the shim
# validates, flips the job to `claiming`, then blocks on `docker pull` while the
# executor re-reads the file afterwards.


@pytest.mark.parametrize(
    "value",
    [
        "v1.2.3\nFOO=bar",  # the one that mattered: `write_current_tag`
        # interpolates the tag into the host .env as
        # `FH_TAG=<tag>`, so a newline is an extra env line
        "v1.2.3\n",  # `$`-anchored regexes accept this; fullmatch does not
        "\nv1.2.3",
        "v1.2.3-rc1",  # RELEASE_TAG_RE's documented non-anchor trap
        "client-v1.2.3",  # the desktop-client tag namespace
        "v1.2.3@sha256:abcd",
        "v1.2",
        "latest",
        "",
        "../../etc/passwd",
        "v1.2.\u0663",  # an Arabic-Indic digit, which `\d` matched
        "v1234567890.0.0",  # past the backend's nine digits a part
    ],
)
def test_the_executor_refuses_a_target_tag_that_is_not_a_release_tag(executor, value):
    assert executor._is_valid_tag(value) is False


def test_the_executor_and_the_backend_share_one_tag_shape(executor):
    """Two copies of the release-tag pattern, in two images: the executor's
    still took any script's digits and unbounded parts after the backend
    had moved to ASCII digits, at most nine a part. The backend offers and hands
    over only what its own pattern accepts, so the executor must accept exactly
    that too."""
    from app.services.release_check import RELEASE_TAG_RE

    assert executor._TAG_RE.pattern == RELEASE_TAG_RE.pattern
    assert executor._TAG_RE.flags == RELEASE_TAG_RE.flags


def test_the_shim_and_the_backend_share_one_tag_shape():
    """The third copy: the root shim's own tag checks (the version it runs and
    the job's target) took unbounded parts after the backend and the executor
    capped them at nine digits."""
    from app.services.release_check import RELEASE_TAG_RE

    checks = [c for c in re.findall(r"=~ \^(\S+)\$ \]\]", SHIM.read_text(encoding="utf-8")) if c.startswith("v")]
    assert len(checks) == 2, checks
    assert set(checks) == {RELEASE_TAG_RE.pattern}


def _shim_in_flight_arms() -> tuple[set[str], set[str]]:
    """(the startup sweep's statuses, the poll loop's stuck-detector arm)."""
    src = SHIM.read_text(encoding="utf-8")
    sweep_line = next(line for line in src.splitlines() if '[ "$status" = "claiming" ]' in line)
    sweep = set(re.findall(r'\[ "\$status" = "([a-z_]+)" \]', sweep_line))
    arms = re.findall(r"^ +([a-z_]+(?:\|[a-z_]+)+)\)$", src, re.M)
    case = [set(arm.split("|")) for arm in arms if "rolling_back" in arm.split("|")]
    assert len(case) == 1, arms
    return sweep, case[0]


def test_the_backend_and_the_shim_agree_on_what_is_in_flight():
    """`release_apply` refuses a new job over one still in flight and reports it
    as the job in progress; the shim fails an in-flight job on restart and
    watches it for a stall. Each kept its own list - the backend's twice over,
    once per function - so a new status added on one side would let the backend
    overwrite a job the shim is still running. `pending` is the backend's own
    (written by `apply`, claimed by the shim's `pending)` arm)."""
    from app.services.release_apply import IN_FLIGHT_STATES

    sweep, case = _shim_in_flight_arms()
    assert sweep == case
    assert case | {"pending"} == IN_FLIGHT_STATES


@pytest.mark.parametrize("value", ["v1.2.3", "v10.20.30", "v0.0.0"])
def test_the_executor_accepts_a_real_release_tag(executor, value):
    assert executor._is_valid_tag(value) is True


def test_a_non_string_target_tag_is_refused(executor):
    """`json.load` yields whatever the file contains - a number, a list, null."""
    for value in (123, ["v1.2.3"], {"tag": "v1.2.3"}, None, True):
        assert executor._is_valid_tag(value) is False


@pytest.mark.parametrize(
    "value",
    ["202608150001 (head)", "head", "202608150001;drop", "../x", "", "abc-def"],
)
def test_the_executor_refuses_a_rollback_head_that_is_not_a_revision(executor, value):
    """`rb_head` is read back from a backend-writable file and handed to
    `alembic stamp`."""
    assert executor._is_valid_head(value) is False


@pytest.mark.parametrize("value", ["202608150001", "abc123def", "0"])
def test_the_executor_accepts_a_real_revision_id(executor, value):
    assert executor._is_valid_head(value) is True


def test_the_shim_rejects_a_tag_by_character_set_not_just_by_line():
    """`grep` exits 0 if ANY line matches, so `grep -Eq '^v...$'` passed a
    target_tag containing a newline. The `case` rejects every character outside
    [0-9.v] before the shape check ever runs."""
    src = SHIM.read_text(encoding="utf-8")
    assert '*[!0-9.v]*) target_tag="" ;;' in src, "the shim no longer rejects the tag by character set"
    assert "grep -Eq '^v[0-9]+" not in src, "the line-oriented anchored grep is back"


# --- audit 2026-09-24: action allowlist + auto-rollback from `latest` ---------


def test_the_executor_refuses_an_unknown_action(executor):
    """Anything but update/rollback used to run the update path with every
    auto-rollback branch switched off (they all test `action == "update"`)."""
    executor.STATE_FILE.write_text(
        json.dumps({"id": "j", "target_tag": "v1.2.3", "action": "wipe", "status": "claiming"})
    )
    assert executor.main() == 1
    state = json.loads(executor.STATE_FILE.read_text())
    assert state["status"] == "failed"
    assert state["error"] == "invalid action"


class _Completed:
    def __init__(self, stdout: str, returncode: int = 0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def test_a_failed_update_from_latest_rolls_back_to_the_resolved_version(executor, monkeypatch):
    """On an install still on the shipped `FH_TAG=latest`, the self-heal brought
    the old image back and then waited for `running_version == "latest"` - which
    is never what a backend reports (it reports its baked FH_VERSION) - so a
    rollback that WORKED was written up as "auto-rollback FAILED ... did not
    become healthy". It must wait for the version `latest` resolved to."""
    executor.ENV_FILE.write_text("FH_TAG=latest\n")
    executor.STATE_FILE.write_text(
        json.dumps({"id": "j", "target_tag": "v1.2.4", "action": "update", "status": "claiming"})
    )
    monkeypatch.setattr(executor, "capture_alembic_head", lambda: None)
    monkeypatch.setattr(executor, "resolve_running_version", lambda: "v1.2.3")
    monkeypatch.setattr(executor, "verify_image_signature", lambda ref: "sha256:" + "a" * 64)
    monkeypatch.setattr(executor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(executor, "HEALTH_TIMEOUT_SEC", 2)  # a regression fails fast

    def fake_run_capture(cmd, env=None):
        # pulls succeed; the forward `up` on v1.2.4 fails; the rollback `up` works
        if "up" in cmd and env and env.get("FH_TAG") == "v1.2.4":
            return 1
        return 0

    monkeypatch.setattr(executor, "run_capture", fake_run_capture)
    # The restored stack reports the version `latest` stood for.
    monkeypatch.setattr(
        executor.subprocess,
        "run",
        lambda *a, **k: _Completed(json.dumps({"running_version": "v1.2.3"})),
    )

    assert executor.main() == 0
    state = json.loads(executor.STATE_FILE.read_text())
    assert state["status"] == "rolled_back", state.get("error")
    assert executor.read_current_tag() == "latest"


def test_an_unresolved_floating_tag_accepts_any_version_but_the_failed_one(executor, monkeypatch):
    monkeypatch.setattr(executor.time, "sleep", lambda _s: None)
    monkeypatch.setattr(executor, "HEALTH_TIMEOUT_SEC", 1)
    monkeypatch.setattr(
        executor.subprocess,
        "run",
        lambda *a, **k: _Completed(json.dumps({"running_version": "v1.2.3"})),
    )
    assert executor.wait_for_backend_health(None, not_tag="v1.2.4") is True
    assert executor.wait_for_backend_health(None, not_tag="v1.2.3") is False


# --- audit 2026-09-24 follow-up: the shim's own health -----------------------


def _heartbeat_fn() -> str:
    src = SHIM.read_text(encoding="utf-8")
    m = re.search(r"^heartbeat\(\) \{.*?^\}", src, re.S | re.M)
    assert m, "shim.sh no longer defines heartbeat()"
    return m.group(0)


def _compose_healthcheck() -> str:
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    test = compose["services"]["updater-shim"]["healthcheck"]["test"]
    assert test[0] == "CMD-SHELL"
    return test[1].replace("$$", "$")  # compose's escape for a literal $


def _run(argv: list[str], env: dict[str, str], cwd: Path | None = None):
    import os
    import subprocess

    # S603: absolute shells running this repo's own script text.
    return subprocess.run(  # noqa: S603
        argv,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_heartbeat_promises_a_grace_or_a_blocking_window(tmp_path):
    import shutil
    import time

    bash = shutil.which("bash")
    assert bash
    hb = tmp_path / "hb"
    script = "set -euo pipefail\n" + _heartbeat_fn() + f"\nHEARTBEAT_FILE={hb}\nHEARTBEAT_GRACE_SEC=30\nheartbeat\n"
    assert _run([bash, "-c", script], {}).returncode == 0
    assert abs(int(hb.read_text()) - (time.time() + 30)) < 5
    assert _run([bash, "-c", script + "heartbeat 1200\n"], {}).returncode == 0
    assert abs(int(hb.read_text()) - (time.time() + 1200)) < 5
    # Under set -e a failed write must not stop the loop it reports on.
    broken = script.replace(f"HEARTBEAT_FILE={hb}", "HEARTBEAT_FILE=/nonexistent/dir/hb")
    assert _run([bash, "-c", broken + "echo alive\n"], {}).stdout.strip() == "alive"


def test_the_healthcheck_reads_what_the_shim_writes(tmp_path):
    import shutil
    import time

    sh = shutil.which("sh")
    assert sh
    check = _compose_healthcheck()
    # Same default path on both sides.
    assert "/tmp/shim-heartbeat" in check
    assert 'HEARTBEAT_FILE="${SHIM_HEARTBEAT_FILE:-/tmp/shim-heartbeat}"' in SHIM.read_text()

    hb = tmp_path / "hb"
    env = {"SHIM_HEARTBEAT_FILE": str(hb)}
    hb.write_text(f"{int(time.time()) + 60}\n")
    assert _run([sh, "-c", check], env).returncode == 0
    hb.write_text(f"{int(time.time()) - 1}\n")
    assert _run([sh, "-c", check], env).returncode != 0
    hb.unlink()
    assert _run([sh, "-c", check], env).returncode != 0


def test_every_blocking_step_extends_the_heartbeat_first():
    """The shim blocks for up to STUCK_THRESHOLD_SEC while pulling and running
    the executor; without a longer promise first, every real update would turn
    the container unhealthy half a minute in."""
    lines = SHIM.read_text(encoding="utf-8").splitlines()

    def preceded_by_long_heartbeat(marker: str) -> bool:
        idx = next(i for i, line in enumerate(lines) if marker in line)
        window = lines[max(0, idx - 15) : idx]
        return any('heartbeat "$STUCK_THRESHOLD_SEC"' in line for line in window)

    assert preceded_by_long_heartbeat('if verify_image "$executor_image" "$executor_tag"; then')
    assert preceded_by_long_heartbeat('docker pull "$executor_image" &')
    assert preceded_by_long_heartbeat("docker run --rm \\")
    loop = lines.index("while true; do")
    assert lines[loop + 1].strip() == 'sleep "$POLL_INTERVAL_SEC" & wait $!'
    assert lines[loop + 2].strip() == "heartbeat"


def _start_shim(tmp_path, *, executor_running: bool, cosign_blocks: bool = False):
    """The real shim.sh with a fake `docker` whose `run` blocks for a minute,
    standing in for an executor that is still working, and a fake `cosign`
    that answers a canned verification - or, with `cosign_blocks`, hangs the
    way a verification against an unreachable Sigstore would."""
    import json
    import os
    import shutil
    import subprocess

    bash = shutil.which("bash")
    assert bash
    fake = tmp_path / "bin"
    fake.mkdir()
    started = tmp_path / ("verify-started" if cosign_blocks else "run-started")
    docker = fake / "docker"
    docker.write_text(f'#!/bin/sh\ncase "$1" in\n  pull) exit 0 ;;\n  run) touch "{started}"; exec sleep 60 ;;\nesac\n')
    docker.chmod(0o755)
    cosign = fake / "cosign"
    cosign.write_text(
        "#!/bin/sh\n"
        + (
            f'touch "{started}"; exec sleep 60\n'
            if cosign_blocks
            else f'printf \'[{{"critical":{{"image":{{"docker-manifest-digest":"sha256:{_DIGEST_PLACEHOLDER}"}}}}}}]\\n\'\n'
        )
    )
    cosign.chmod(0o755)
    state = tmp_path / "state" / "current_job.json"
    if executor_running or cosign_blocks:
        assert shutil.which("jq"), "the shim needs jq to claim a job"
        state.parent.mkdir()
        state.write_text(json.dumps({"id": "t", "status": "pending", "target_tag": "v9.9.9", "action": "update"}))
    env = {
        "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "TMPDIR": str(tmp_path),
        "SHIM_STATE_FILE": str(state),
        "SHIM_POLL_INTERVAL_SEC": "1" if (executor_running or cosign_blocks) else "30",
        "SHIM_HEARTBEAT_FILE": str(tmp_path / "hb"),
    }
    # A FILE, not a pipe: the orphaned fake executor keeps its stdout open, and
    # a pipe would make reading the output wait out its minute.
    out = (tmp_path / "shim.log").open("w")
    # S603: bash running this repo's own script.
    proc = subprocess.Popen(  # noqa: S603
        [bash, str(SHIM)],
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    ready = started if (executor_running or cosign_blocks) else tmp_path / "hb"
    return proc, ready, tmp_path / "shim.log"


_DIGEST_PLACEHOLDER = "cd" * 32


@pytest.mark.parametrize("executor_running", [False, True], ids=["idle", "executor-running"])
def test_sigterm_stops_the_shim_at_once(tmp_path, executor_running):
    """As PID 1 the shim ignored SIGTERM, so every `docker stop` of it waited out
    Docker's 10s grace for a SIGKILL - on every update, because the executor
    recreates the shim as its last step, while the shim is still blocked in that
    executor's `docker run`. Measured against the released image as PID 1:
    30.1s to stop (-t 30, exit 137) before, 0.1s and exit 0 after.

    This runs the shim as an ordinary process, where an UNtrapped SIGTERM kills
    bash with -15 (fails the exit-code check), and a trap on a FOREGROUND child
    is deferred until that child's minute is up (fails the timeout). Only a
    trap plus an interruptible wait passes both."""
    import os
    import signal
    import subprocess
    import time

    proc, ready, log = _start_shim(tmp_path, executor_running=executor_running)
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert proc.poll() is None, log.read_text()
            assert time.monotonic() < deadline, "the shim never reached its blocking step"
            time.sleep(0.1)
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pytest.fail("the shim did not exit within 5s of SIGTERM:\n" + log.read_text())
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert proc.returncode == 0, log.read_text()
    assert "received SIGTERM - exiting" in log.read_text()


def test_sigterm_interrupts_a_blocking_signature_check(tmp_path):
    """The signature check is a network call to Sigstore and the registry; run
    inside a command substitution it would hold a `docker stop` of the shim
    for as long as it hangs, exactly as the executor's `docker run` once did."""
    import os
    import signal
    import subprocess
    import time

    proc, ready, log = _start_shim(tmp_path, executor_running=True, cosign_blocks=True)
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert proc.poll() is None, log.read_text()
            assert time.monotonic() < deadline, "the shim never reached the signature check"
            time.sleep(0.1)
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pytest.fail("the shim did not exit within 5s of SIGTERM during cosign:\n" + log.read_text())
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert proc.returncode == 0, log.read_text()


# --- audit 2026-10-30: the privileged side treats /state as hostile ------------
#
# /state (data/updater) is owned by uid 1000 and mounted read-write into the
# backend AND the worker, while the executor runs as root with the host checkout
# mounted. Every executor write there used to go through a PREDICTABLE temp name
# with write_text (which follows a symlink), with a truncate-in-place fallback -
# so a path planted in that directory could turn "code execution in the app
# container" into "write any file under the operator's checkout, as root". The
# shim is the enforcement point for the two rules the API also applies (an update
# only moves forward; a rollback goes only where the shim saw the stack before),
# because it alone chooses which executor image runs - and both sides verify the
# images' signatures before running or deploying anything.


def _victim(executor) -> Path:
    victim = executor.WORKSPACE / "scripts" / "backup.sh"
    victim.parent.mkdir(parents=True, exist_ok=True)
    victim.write_text("#!/bin/sh\necho real\n")
    return victim


@pytest.mark.parametrize("writer", ["write_job_field", "log_line", "add_warning"])
def test_a_symlink_planted_at_the_state_file_is_never_written_through(executor, writer):
    victim = _victim(executor)
    executor.STATE_FILE.symlink_to(victim)
    if writer == "write_job_field":
        executor.write_job_field(status="pulling")
    else:
        getattr(executor, writer)("planted")
    assert victim.read_text() == "#!/bin/sh\necho real\n"
    assert executor.STATE_FILE.is_symlink(), "the read is refused, so nothing is written at all"


def test_a_symlink_planted_at_the_rollback_file_is_replaced_not_followed(executor):
    victim = _victim(executor)
    executor.ROLLBACK_FILE.symlink_to(victim)
    executor._write_rollback_file("v2.4.0", "202607300001")
    assert victim.read_text() == "#!/bin/sh\necho real\n"
    assert not executor.ROLLBACK_FILE.is_symlink()
    assert json.loads(executor.ROLLBACK_FILE.read_text())["tag"] == "v2.4.0"


def test_a_planted_temp_name_cannot_capture_a_write(executor):
    """The temp file used to be `.current_job.json.tmp`, written with
    write_text: a symlink pre-planted under that name received the root
    write. The name is random now and the file is created exclusively."""
    victim = _victim(executor)
    executor.STATE_FILE.write_text(json.dumps({"status": "queued"}))
    (executor.STATE_FILE.parent / ".current_job.json.tmp").symlink_to(victim)
    executor.write_job_field(status="pulling")
    assert victim.read_text() == "#!/bin/sh\necho real\n"
    assert json.loads(executor.STATE_FILE.read_text())["status"] == "pulling"


def test_a_symlinked_state_file_is_not_read(executor):
    real = executor.WORKSPACE / "job.json"
    real.write_text(json.dumps({"id": "j", "target_tag": "v1.2.3", "action": "update"}))
    executor.STATE_FILE.symlink_to(real)
    assert executor._read_json(executor.STATE_FILE) is None
    with pytest.raises(SystemExit):
        executor.read_job()
    executor.STATE_FILE.unlink()
    executor.STATE_FILE.write_text(real.read_text())
    assert executor.read_job()["id"] == "j"
    assert executor._read_json(executor.STATE_FILE.parent) is None, "a directory is not a job"


def test_no_executor_write_goes_through_a_path_the_backend_can_plant():
    """Text pin for the whole class: no write_text or read_text on a /state
    path, no in-place fallback, and the one writer creates its temp file
    exclusively under a random name in the target's directory."""
    src = EXECUTOR.read_text(encoding="utf-8")
    for forbidden in (
        "STATE_FILE.write_text(",
        "ROLLBACK_FILE.write_text(",
        "tmp.write_text(",
        "ENV_FILE.write_text(",
        "STATE_FILE.read_text(",
        "ROLLBACK_FILE.read_text(",
    ):
        assert forbidden not in src, forbidden
    writer = src[src.index("def _replace_file") : src.index("def _write_state_text")]
    assert "tempfile.mkstemp(dir=str(path.parent)" in writer
    assert "os.replace(" in writer
    assert ".write_text(" not in writer, "a fallback through the target path is back"
    reader = src[src.index("def _read_json") : src.index("def read_job")]
    assert "os.O_NOFOLLOW" in reader and "stat.S_ISREG" in reader


# --- the .env rewrite: atomic, because .env is the one file nobody can restore --


def test_the_env_rewrite_is_atomic_and_keeps_the_mode(executor):
    """.env holds JWT_SECRET - the root of every Fernet key - and is
    deliberately absent from the backups, so a truncate-then-write was one
    crash away from an instance nobody can recover."""
    executor.ENV_FILE.write_text("FH_TAG=v2.4.0\nJWT_SECRET=s\n")
    executor.ENV_FILE.chmod(0o600)
    inode_before = executor.ENV_FILE.stat().st_ino
    executor.write_current_tag("v2.5.0")
    assert executor.ENV_FILE.read_text() == "FH_TAG=v2.5.0\nJWT_SECRET=s\n"
    assert executor.ENV_FILE.stat().st_mode & 0o777 == 0o600
    assert executor.ENV_FILE.stat().st_ino != inode_before, "still rewritten in place"
    leftovers = [p.name for p in executor.WORKSPACE.iterdir() if p.name.startswith(".env.")]
    assert not leftovers, leftovers
    src = EXECUTOR.read_text(encoding="utf-8")
    body = src[src.index("def write_current_tag") : src.index("def _compose_env")]
    assert "_replace_file(" in body and ".write_text(" not in body


def test_a_symlinked_env_is_rewritten_through_its_target(executor):
    """An operator may keep .env elsewhere and link it; /workspace is theirs,
    so the link is followed - to its target, which is replaced atomically with
    its own mode. The link itself stays."""
    real = executor.WORKSPACE / "etc" / "fileheron.env"
    real.parent.mkdir()
    real.write_text("FH_TAG=v2.4.0\n")
    real.chmod(0o600)
    executor.ENV_FILE.symlink_to(real)
    executor.write_current_tag("v2.5.0")
    assert executor.ENV_FILE.is_symlink()
    assert real.read_text() == "FH_TAG=v2.5.0\n"
    assert real.stat().st_mode & 0o777 == 0o600


def test_an_env_that_is_not_a_regular_file_is_refused(executor):
    executor.ENV_FILE.mkdir()
    with pytest.raises(OSError):
        executor.write_current_tag("v2.5.0")


# --- the shim: the enforcement point ------------------------------------------


def _pending_arm() -> str:
    src = SHIM.read_text(encoding="utf-8")
    return src[src.index("        pending)") : src.index("        pulling|running|restarting|claiming|rolling_back)")]


def _shim_fn(name: str) -> str:
    src = SHIM.read_text(encoding="utf-8")
    body = src[src.index(f"{name}() {{") :]
    return body[: body.index("\n}\n") + 3]


_RECORD = '{"tag": "v2.35.0"}\n'


def _shim_fail_job(tmp_path, *, umask: str = "022", plant: str | None = None, swap_in: str | None = None):
    """The real shim.sh's fail_job against a /state the backend owns, beside the
    shim's private rollback record - the file an attacker wants written.

    plant:   a symlink pre-planted at the temp name the write draws ("record":
             to the record; "dangling": to a file that does not exist), as a
             backend that guessed the name would - a fake `od` makes it
             predictable.
    swap_in: the race of B7-01: a fake `date` (it ran between the old mktemp and
             the `>` that reopened its name by name) or a fake `jq` (it runs once
             the redirection has opened the file) first replaces every temp file
             in /state with a symlink to the record."""
    import os
    import shutil

    bash = shutil.which("bash")
    assert bash and shutil.which("jq") and shutil.which("od")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    state = state_dir / "current_job.json"
    state.write_text(json.dumps({"id": "job-1", "status": "pending", "target_tag": "v2.31.0", "tag": "v2.30.0"}))
    victim = tmp_path / "private" / "rollback_target.json"
    victim.parent.mkdir()
    victim.write_text(_RECORD)
    victim.chmod(0o600)
    fake = tmp_path / "bin"
    fake.mkdir()
    swap = f'for f in "{state_dir}"/.state.*; do [ -e "$f" ] || continue; rm -f "$f"; ln -s "{victim}" "$f"; done\n'
    for name in ("date", "jq"):
        (fake / name).write_text(f'#!/bin/sh\n{swap if swap_in == name else ""}exec {shutil.which(name)} "$@"\n')
    if plant is not None:
        (fake / "od").write_text("#!/bin/sh\necho ' ab ab ab ab ab ab ab ab ab ab ab ab'\n")
        target = victim if plant == "record" else victim.parent / "created-by-the-write"
        (state_dir / (".state." + "ab" * 12)).symlink_to(target)
    for f in fake.iterdir():
        f.chmod(0o755)
    script = (
        f"set -euo pipefail\nSTATE_FILE={state}\nSTATE_DIR={state_dir}\numask {umask}\n"
        + _shim_fn("log")
        + _shim_fn("write_state")
        + _shim_fn("fail_job")
        + 'if fail_job "boom"; then echo WROTE; else echo REFUSED; fi\n'
    )
    r = _run([bash, "-c", script], {"PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}"})
    return r, state, victim


@pytest.mark.parametrize("swap_in", ["date", "jq"])
def test_a_symlink_swapped_in_after_the_temp_file_exists_receives_nothing(tmp_path, swap_in):
    """B7-01: the shim created its temp file with mktemp and then reopened it BY
    NAME for jq's output, after a $(date) fork, as root with DAC_OVERRIDE. /state
    is uid 1000's, so code execution in the backend could unlink the temp file
    in that window and plant a symlink to /private/rollback_target.json: the job
    JSON, an attacker-chosen `tag` included, became the record a Rollback is
    bound to. The chmod by name followed the link too."""
    r, _state, victim = _shim_fail_job(tmp_path, swap_in=swap_in)
    assert r.returncode == 0, r.stderr
    assert victim.read_text() == _RECORD, "the root write went through the planted symlink"
    assert victim.stat().st_mode & 0o777 == 0o600, "the chmod followed the planted symlink"


@pytest.mark.parametrize("plant", ["record", "dangling"])
def test_noclobber_refuses_a_link_to_a_file_or_to_nothing_at_the_temp_name(tmp_path, plant):
    """A backend that guessed the random temp name and planted a link to a
    regular file or to nothing gets a refused write. Not a link to anything else:
    bash adds O_EXCL only when stat() fails, so a link to a FIFO or a device is
    opened and followed - the name staying unguessable is what keeps those out."""
    r, state, victim = _shim_fail_job(tmp_path, plant=plant)
    assert r.stdout.splitlines()[-1] == "REFUSED", "the planted name was not the one drawn, or it was written through"
    assert victim.read_text() == _RECORD and victim.stat().st_mode & 0o777 == 0o600
    assert not (victim.parent / "created-by-the-write").exists()
    assert json.loads(state.read_text())["status"] == "pending"


def test_the_shim_enforces_the_api_rules_inside_the_privileged_boundary():
    """`DOWNGRADE_REFUSED` and the rollback target used to be decided only by
    the backend, from files it owns. The shim repeats both: the running version
    comes from the docker daemon (the image label), never from the job file."""
    pending = _pending_arm()
    assert "update|rollback) ;;" in pending, "an unknown action is no longer refused by the shim"
    assert 'version_lt "$target_tag" "$running"' in pending
    assert "downgrade refused" in pending
    assert "rollback_target.json" in pending and "rollback refused" in pending
    assert "running=$(running_backend_version)" in pending
    fn = _shim_fn("running_backend_version")
    assert "docker inspect" in fn and "org.opencontainers.image.version" in fn
    assert "STATE_FILE" not in fn, "the running version must come from the daemon, never from the job"


def test_the_shim_verifies_the_executor_image_and_runs_it_by_digest():
    pending = _pending_arm()
    verify = pending.index('if verify_image "$executor_image" "$executor_tag"; then')
    pull = pending.index('docker pull "$executor_image" &')
    run = pending.index("docker run --rm \\")
    assert verify < pull < run
    assert 'executor_image="ghcr.io/$GHCR_OWNER/fileheron-updater-executor@$VERIFIED_DIGEST"' in pending
    assert "wait $!" in _shim_fn("verify_image"), "cosign must run as `cmd & wait $!` so SIGTERM can interrupt it"
    fn = _shim_fn("verify_image")
    assert "cosign verify" in fn
    assert "--certificate-oidc-issuer" in fn and "--certificate-identity-regexp" in fn
    assert "sha256:[0-9a-f]{64}" in fn, "the digest cosign reports is not shape-checked"
    src = SHIM.read_text(encoding="utf-8")
    assert 'OIDC_ISSUER="https://token.actions.githubusercontent.com"' in src
    assert "server-release.yml@refs/tags/$2" in fn, (
        "the default identity no longer names the release workflow on the image's own tag"
    )
    # Unsigned is allowed for exactly one case: a rollback to the recorded version.
    assert '[ "$action" = "rollback" ] && [ "$bound" = 1 ]' in pending


def test_the_executor_container_sheds_capabilities():
    src = SHIM.read_text(encoding="utf-8")
    start = src.index("docker run --rm \\")
    block = src[start : src.index('"$executor_image" &', start)]
    assert "--security-opt no-new-privileges" in block
    assert "--cap-drop ALL" in block
    for cap in ("CHOWN", "DAC_OVERRIDE", "DAC_READ_SEARCH", "FOWNER", "SETUID", "SETGID"):
        assert f"--cap-add {cap}" in block, cap
    assert "--pids-limit" in block and "--memory" in block
    assert "EXECUTOR_REQUIRE_SIGNATURE=$REQUIRE_SIGNATURE" in block
    assert "EXECUTOR_SIGNER_IDENTITY_RE=$SIGNER_IDENTITY_RE" in block


@pytest.mark.parametrize(
    ("a", "b", "lt"),
    [
        ("v1.2.3", "v1.2.4", True),
        ("v1.9.9", "v2.0.0", True),
        ("v2.0.0", "v2.0.0", False),
        ("v2.10.0", "v2.9.0", False),
        ("v10.0.0", "v9.9.9", False),
        ("v2.28.0", "v2.29.0", True),
    ],
)
def test_the_shims_version_compare_is_numeric(a, b, lt):
    import shutil

    bash = shutil.which("bash")
    assert bash
    script = (
        "set -euo pipefail\n" + _shim_fn("version_lt") + f"\nif version_lt {a} {b}; then echo lt; else echo ge; fi\n"
    )
    assert _run([bash, "-c", script], {}).stdout.strip() == ("lt" if lt else "ge")


_DIGEST = "ab" * 32


def _shim_job(
    tmp_path,
    job: dict,
    *,
    running: str = "v2.0.0",
    cosign_ok: bool = True,
    require_signature: str = "true",
    recorded: str | None = None,
    private: bool = True,
    digest: str = "sha256:" + _DIGEST,
    identity_re: str = "",
    subject: str = "",
    probe_rc: int = 0,
):
    """The real shim.sh against a fake `docker` (inspect answers the running
    backend's version label, pull succeeds, run records its argv and leaves the
    job healthy) and a fake `cosign` (ok or not). Returns the terminal state,
    the recorded calls, the log and the private dir once the job is terminal
    and the shim has had one more poll tick to settle its records."""
    import os
    import shutil
    import signal
    import subprocess
    import time
    from types import SimpleNamespace

    bash = shutil.which("bash")
    assert bash
    assert shutil.which("jq"), "the shim needs jq to read a job"
    fake = tmp_path / "bin"
    fake.mkdir()
    calls = tmp_path / "docker-calls"
    cosign_calls = tmp_path / "cosign-calls"
    state = tmp_path / "state" / "current_job.json"
    state.parent.mkdir()
    private_dir = tmp_path / "private"
    if private:
        private_dir.mkdir()
    if recorded is not None:
        (private_dir / "rollback_target.json").write_text(json.dumps({"tag": recorded}))
    (fake / "docker").write_text(
        "#!/bin/sh\n"
        f'printf \'%s\\n\' "$*" >> "{calls}"\n'
        'case "$1" in\n'
        "  inspect) printf '%s\\n' \"$FAKE_RUNNING\" ;;\n"
        "  pull) exit 0 ;;\n"
        # The host-path check runs the image for its shell (--entrypoint); it
        # answers FAKE_PROBE_RC. Any other run is the executor.
        '  run) case "$*" in *--entrypoint*) exit "$FAKE_PROBE_RC" ;; esac\n'
        f'       jq \'. + {{status: "healthy"}}\' "{state}" > "{state}.new" && mv "{state}.new" "{state}" ;;\n'
        "esac\n"
    )
    (fake / "cosign").write_text(
        "#!/bin/sh\n"
        f'printf \'%s\\n\' "$*" >> "{cosign_calls}"\n'
        '[ "$FAKE_COSIGN_OK" = 1 ] || { echo "no matching signatures" >&2; exit 1; }\n'
        # Like cosign 3.1: the workflow ref is checked on the certificate
        # (FAKE_COSIGN_SUBJECT is its subject), and the answer names no subject.
        "want= prev=\n"
        'for a in "$@"; do [ "$prev" = --certificate-github-workflow-ref ] && want=$a; prev=$a; done\n'
        'if [ -n "$want" ]; then\n'
        '  case "$FAKE_COSIGN_SUBJECT" in\n'
        '    *"@$want") ;;\n'
        '    *) echo "expected GithubWorkflowRef to be $want" >&2; exit 1 ;;\n'
        "  esac\n"
        "fi\n"
        'printf \'[{"critical":{"image":{"docker-manifest-digest":"%s"}},"optional":{}}]\\n\' "$FAKE_COSIGN_DIGEST"\n'
    )
    for f in (fake / "docker", fake / "cosign"):
        f.chmod(0o755)
    state.write_text(json.dumps({"id": "job-1", "status": "pending", **job}))
    env = {
        "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "TMPDIR": str(tmp_path),
        "SHIM_STATE_FILE": str(state),
        "SHIM_PRIVATE_DIR": str(private_dir),
        "SHIM_POLL_INTERVAL_SEC": "1",
        "SHIM_HEARTBEAT_FILE": str(tmp_path / "hb"),
        "COMPOSE_PROJECT_NAME": "t",
        "GHCR_OWNER": "owner",
        "SHIM_REQUIRE_SIGNATURE": require_signature,
        "FAKE_RUNNING": running,
        "FAKE_COSIGN_OK": "1" if cosign_ok else "0",
        "FAKE_COSIGN_DIGEST": digest,
        "FAKE_COSIGN_SUBJECT": subject,
        "FAKE_PROBE_RC": str(probe_rc),
        "SHIM_SIGNER_IDENTITY_RE": identity_re,
    }
    log = tmp_path / "shim.log"
    out = log.open("w")
    # S603: bash running this repo's own script.
    proc = subprocess.Popen(  # noqa: S603
        [bash, str(SHIM)],
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 20
        while True:
            assert proc.poll() is None, log.read_text()
            try:
                status = json.loads(state.read_text()).get("status")
            except ValueError:
                status = None
            if status in ("healthy", "failed", "rolled_back"):
                break
            assert time.monotonic() < deadline, "the job never ended:\n" + log.read_text()
            time.sleep(0.2)
        time.sleep(2.5)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out.close()
    return SimpleNamespace(
        state=json.loads(state.read_text()),
        docker=calls.read_text().splitlines() if calls.exists() else [],
        cosign=cosign_calls.read_text().splitlines() if cosign_calls.exists() else [],
        log=log.read_text(),
        private=private_dir,
    )


def _ran(result) -> list[str]:
    """The executor runs: every `docker run` but the host-path check."""
    return [c for c in result.docker if c.startswith("run ") and "--entrypoint" not in c]


def _probed(result) -> list[str]:
    return [c for c in result.docker if c.startswith("run ") and "--entrypoint" in c]


@pytest.mark.parametrize("probe_rc", [1, 125])
def test_host_paths_that_are_not_this_install_fail_the_job_before_the_executor(tmp_path, probe_rc):
    """UPDATER_HOST_WORKSPACE / _STATE shipped as /opt/fileHeron in .env.example,
    so an install made by hand anywhere else handed the executor a directory
    docker created empty (125 now: `--mount` refuses a missing source), or
    another install's checkout (1: the mark is not there)."""
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, running="v2.0.0", probe_rc=probe_rc)
    assert r.state["status"] == "failed", r.log
    assert "UPDATER_HOST_WORKSPACE=" in r.state["error"] and "UPDATER_HOST_STATE=" in r.state["error"], r.state
    assert "nothing was changed" in r.state["error"]
    assert len(_probed(r)) == 1 and not _ran(r), r.docker
    assert not list((tmp_path / "state").glob(".shim-mark-*")), "the mark must not outlive the check"


def test_the_host_path_check_sees_a_mark_through_both_paths(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, running="v2.0.0")
    assert r.state["status"] == "healthy", r.log
    (probe,) = _probed(r)
    (run,) = _ran(r)
    assert r.docker.index(probe) < r.docker.index(run)
    mark = re.search(r"/probe/state/(\.shim-mark-[0-9a-f]{24}) ", probe)
    assert mark, probe
    assert f"/probe/workspace/data/updater/{mark.group(1)}" in probe
    assert "test -f /probe/workspace/docker-compose.yml" in probe
    assert "--network none" in probe and "--read-only" in probe and "--cap-drop ALL" in probe
    # --mount refuses a missing source; -v would create it, root-owned, on the host.
    for call in (probe, run):
        assert "--mount type=bind,source=" in call
        assert " -v /opt" not in call and ":/workspace" not in call and ":/state" not in call, call
    assert "@sha256:" in probe.split("--entrypoint /bin/sh ")[1].split()[0], "the check runs the verified image"


def test_an_update_is_verified_pulled_by_digest_and_recorded(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, running="v2.0.0")
    assert r.state["status"] == "healthy", r.log
    assert len(r.cosign) == 1 and "ghcr.io/owner/fileheron-updater-executor:v2.1.0" in r.cosign[0]
    pulls = [c for c in r.docker if c.startswith("pull ")]
    assert pulls == [f"pull ghcr.io/owner/fileheron-updater-executor@sha256:{_DIGEST}"]
    (run,) = _ran(r)
    assert run.endswith(f"ghcr.io/owner/fileheron-updater-executor@sha256:{_DIGEST}")
    assert "--cap-drop ALL" in run and "--security-opt no-new-privileges" in run
    assert r.docker.index(pulls[0]) < r.docker.index(run)
    # The version that was running is now the only legitimate rollback target.
    assert json.loads((r.private / "rollback_target.json").read_text()) == {"tag": "v2.0.0"}
    assert not (r.private / "claim.json").exists()


def test_a_downgrade_disguised_as_an_update_is_refused_by_the_shim(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v1.9.0"}, running="v2.0.0")
    assert r.state["status"] == "failed"
    assert "downgrade refused" in r.state["error"] and "v2.0.0" in r.state["error"]
    assert not _ran(r) and not r.cosign


def test_a_redeploy_of_the_running_version_is_allowed(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.0.0"}, running="v2.0.0")
    assert r.state["status"] == "healthy", r.log


def test_an_unknown_action_is_refused_by_the_shim(tmp_path):
    r = _shim_job(tmp_path, {"action": "wipe", "target_tag": "v2.1.0"})
    assert r.state["status"] == "failed" and r.state["error"] == "invalid action"
    assert not _ran(r)


def test_an_unsigned_executor_image_is_never_run_for_an_update(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, cosign_ok=False)
    assert r.state["status"] == "failed"
    assert "no valid signature" in r.state["error"]
    assert not _ran(r) and not [c for c in r.docker if c.startswith("pull ")]
    assert not (r.private / "rollback_target.json").exists()


def test_a_digest_of_two_lines_is_no_digest(tmp_path):
    """The shim checked the verified digest with `grep -Eqx`, which matches line
    by line: a value of two lines passed as long as one of them looked like a
    digest, and the shim went on to pull `...@<both lines>`. The whole value has
    to be one sha256 digest. (The JSON escape reaches jq, which prints a newline.)"""
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, digest=f"latest\\nsha256:{_DIGEST}")
    assert r.state["status"] == "failed", r.log
    assert "no valid signature" in r.state["error"]
    assert "produced no sha256 digest" in r.log
    assert not _ran(r) and not [c for c in r.docker if c.startswith("pull ")]


def test_the_signature_opt_out_runs_by_tag_and_says_so(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.1.0"}, require_signature="false")
    assert r.state["status"] == "healthy", r.log
    assert not r.cosign
    assert _ran(r)[0].endswith("ghcr.io/owner/fileheron-updater-executor:v2.1.0")
    assert "signature verification is OFF" in r.log


def test_a_rollback_to_a_version_the_shim_did_not_record_is_refused(tmp_path):
    r = _shim_job(tmp_path, {"action": "rollback", "target_tag": "v1.8.0"}, running="v2.0.0", recorded="v1.9.0")
    assert r.state["status"] == "failed"
    assert "rollback refused" in r.state["error"] and "v1.9.0" in r.state["error"]
    assert not _ran(r)


def test_a_recorded_rollback_may_run_an_executor_that_predates_signing(tmp_path):
    r = _shim_job(
        tmp_path, {"action": "rollback", "target_tag": "v1.9.0"}, running="v2.0.0", recorded="v1.9.0", cosign_ok=False
    )
    assert r.state["status"] == "healthy", r.log
    assert "predates image signing" in r.log
    assert _ran(r)[0].endswith("ghcr.io/owner/fileheron-updater-executor:v1.9.0")
    # Rolling back makes the version just left the next rollback target.
    assert json.loads((r.private / "rollback_target.json").read_text()) == {"tag": "v2.0.0"}


def test_a_rollback_runs_the_running_releases_executor(tmp_path):
    """Audit 2026-11-19: the target's executor is OLDER and may predate the
    hand-over check, so the backend could rewrite the job while the shim
    blocked on cosign. A rollback to a signed release runs the running one's."""
    r = _shim_job(tmp_path, {"action": "rollback", "target_tag": "v2.30.0"}, running="v2.31.0", recorded="v2.30.0")
    assert r.state["status"] == "healthy", r.log
    verified = [c for c in r.cosign if "fileheron-updater-executor" in c]
    assert verified and all(c.endswith("fileheron-updater-executor:v2.31.0") for c in verified), r.cosign
    run = _ran(r)[0]
    for env in ("EXECUTOR_JOB_ID=job-1", "EXECUTOR_TARGET_TAG=v2.30.0", "EXECUTOR_ACTION=rollback"):
        assert env in run, run
    assert json.loads((r.private / "rollback_target.json").read_text()) == {"tag": "v2.31.0"}


def test_an_update_runs_the_targets_executor_and_hands_the_job_over(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v2.31.0"}, running="v2.30.0")
    assert r.state["status"] == "healthy", r.log
    verified = [c for c in r.cosign if "fileheron-updater-executor" in c]
    assert verified and all(c.endswith("fileheron-updater-executor:v2.31.0") for c in verified), r.cosign
    run = _ran(r)[0]
    for env in ("EXECUTOR_JOB_ID=job-1", "EXECUTOR_TARGET_TAG=v2.31.0", "EXECUTOR_ACTION=update"):
        assert env in run, run


_IDENTITY = "https://github.com/owner/fileHeron/.github/workflows/server-release.yml@refs/tags/"


@pytest.mark.parametrize(
    ("job", "running", "signed_as"),
    [
        ({"action": "update", "target_tag": "v2.31.0"}, "v2.30.0", "v2.31.0"),
        ({"action": "rollback", "target_tag": "v2.30.0"}, "v2.31.0", "v2.31.0"),
    ],
    ids=["update", "rollback"],
)
def test_the_executor_signature_must_name_the_tag_it_was_released_as(tmp_path, job, running, signed_as):
    """B7-02: cosign accepted any `refs/tags/vX.Y.Z` identity, and GHCR tags are
    mutable: a leaked write:packages token could point :v2.37.0 at the image
    signed for v2.30.0 and the shim ran it. The identity is now the exact one of
    the tag the image is pulled as; the executor gets no regexp, so it binds the
    app images to their tag the same way."""
    recorded = job["target_tag"] if job["action"] == "rollback" else None
    r = _shim_job(tmp_path, job, running=running, recorded=recorded)
    assert r.state["status"] == "healthy", r.log
    (call,) = r.cosign
    assert f"--certificate-identity {_IDENTITY}{signed_as} " in call, call
    assert "--certificate-identity-regexp" not in call
    assert call.endswith(f"fileheron-updater-executor:{signed_as}")
    assert "EXECUTOR_SIGNER_IDENTITY_RE= " in _ran(r)[0], "the executor must not get an any-tag regexp"


@pytest.mark.parametrize(("subject_tag", "ok"), [("v2.31.0", True), ("v2.30.0", False), (None, False)])
def test_a_forks_identity_regexp_still_binds_the_tag(tmp_path, subject_tag, ok):
    """A fork that renamed the repository sets SHIM_SIGNER_IDENTITY_RE, which
    cosign checks; the same certificate must then still carry the tag as its
    workflow ref. The shim read the tag from the subject in cosign's answer
    until cosign 3.1 stopped printing one, which refused every fork's update."""
    custom = r"^https://github\.com/acme/renamed/\.github/workflows/server-release\.yml@refs/tags/v.*$"
    subject = (
        ""
        if subject_tag is None
        else f"https://github.com/acme/renamed/.github/workflows/server-release.yml@refs/tags/{subject_tag}"
    )
    r = _shim_job(
        tmp_path, {"action": "update", "target_tag": "v2.31.0"}, running="v2.30.0", identity_re=custom, subject=subject
    )
    (call,) = r.cosign
    assert f"--certificate-identity-regexp {custom} --certificate-github-workflow-ref refs/tags/v2.31.0 " in call, call
    if ok:
        assert r.state["status"] == "healthy", r.log
        assert f"EXECUTOR_SIGNER_IDENTITY_RE={custom} " in _ran(r)[0]
    else:
        assert r.state["status"] == "failed" and "no valid signature" in r.state["error"], r.log
        assert not _ran(r)


def test_an_unrecorded_rollback_is_warned_not_refused(tmp_path):
    """The first rollback after the shim that records versions is installed has
    no record yet (the installing job was claimed by the previous shim)."""
    r = _shim_job(tmp_path, {"action": "rollback", "target_tag": "v1.9.0"}, running="v2.0.0")
    assert r.state["status"] == "healthy", r.log
    assert "no recorded rollback target" in r.log


def test_an_unrecorded_rollback_to_an_unsigned_image_is_still_refused(tmp_path):
    r = _shim_job(tmp_path, {"action": "rollback", "target_tag": "v1.9.0"}, running="v2.0.0", cosign_ok=False)
    assert r.state["status"] == "failed"
    assert "no valid signature" in r.state["error"]


def test_an_unknown_running_version_skips_the_downgrade_check_with_a_warning(tmp_path):
    r = _shim_job(tmp_path, {"action": "update", "target_tag": "v1.0.0"}, running="0.0.0-dev")
    assert r.state["status"] == "healthy", r.log
    assert "version is unknown" in r.log
    assert not (r.private / "rollback_target.json").exists(), "nothing known, nothing recorded"


def test_a_missing_private_mount_only_disables_the_binding(tmp_path):
    r = _shim_job(tmp_path, {"action": "rollback", "target_tag": "v1.9.0"}, private=False)
    assert r.state["status"] == "healthy", r.log
    assert "is not mounted" in r.log


# --- the images, the compose definition and the workflow that signs ---------


def test_both_updater_images_carry_cosign():
    for name in ("updater-shim", "updater-executor"):
        text = (ROOT / "docker" / name / "Dockerfile").read_text(encoding="utf-8")
        assert re.search(r'apk add --no-cache .*"cosign=~\d+"', text), name


def test_the_shim_container_is_hardened_and_owns_the_private_dir():
    import yaml

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["updater-shim"]
    assert svc["cap_drop"] == ["ALL"]
    assert svc["cap_add"] == ["DAC_OVERRIDE"], "the /state dir is uid 1000; nothing else is needed"
    assert svc["read_only"] is True
    assert "/tmp" in svc["tmpfs"]
    assert svc["pids_limit"] > 0
    assert svc["environment"]["HOME"] == "/tmp"
    assert "SHIM_REQUIRE_SIGNATURE" in svc["environment"]
    assert any(v.endswith("/data/updater-private:/private") for v in svc["volumes"])
    others = [
        name
        for name, s in compose["services"].items()
        if name != "updater-shim" and any("updater-private" in v for v in s.get("volumes", []))
    ]
    assert others == [], f"the private dir is the shim's alone, not {others}"
    # The dev file uses compose's `!override` tag, which PyYAML cannot load:
    # read the service block as text instead.
    dev = (ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    block = dev[dev.index("\n  updater-shim:\n") + 1 :]
    block = block[: next((m.start() for m in re.finditer(r"^  [a-z][a-z-]*:\n", block[1:], re.M)), len(block)) + 1]
    keys = re.findall(r"^    ([a-z_]+):", block, re.M)
    assert keys == ["build", "image", "environment"], f"the dev override must inherit the hardening: {keys}"
    # compose merges `environment` per key: the dev shim names its own checkout
    # (test_ops_scripts.py) and inherits every other variable, HOME and the
    # signature switch included.
    env_keys = re.findall(r"^      ([A-Z_]+):", block, re.M)
    assert env_keys == ["UPDATER_HOST_WORKSPACE", "UPDATER_HOST_STATE"], env_keys
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "data/updater-private/" in gitignore


def _workflow(name: str) -> dict:
    import yaml

    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_every_release_image_is_signed_by_the_workflow():
    """The identity the shim and the executor verify is this workflow on a
    release tag, so the signing must happen HERE, with the OIDC token, for every
    matrix leg - the boot-smoked backend included, after its push."""
    wf = _workflow("server-release.yml")
    build = wf["jobs"]["build"]
    assert build["permissions"]["id-token"] == "write"
    installer = [s for s in build["steps"] if str(s.get("uses", "")).startswith("sigstore/cosign-installer@")]
    assert len(installer) == 1
    assert re.fullmatch(r"sigstore/cosign-installer@[0-9a-f]{40}", installer[0]["uses"]), "pin it by SHA"
    signing = [s for s in build["steps"] if "cosign sign --yes" in str(s.get("run", ""))]
    conditions = [str(s.get("if", "")) for s in signing]
    assert any("boot_smoke != true" in c for c in conditions), "the direct-push legs are not signed"
    assert any("boot_smoke == true" in c for c in conditions), "the boot-smoked backend is not signed"
    for job in ("gate", "release"):
        assert "id-token" not in wf["jobs"][job].get("permissions", {}), f"{job} does not sign"
    assert "id-token" not in _workflow("promote-release.yml")["jobs"]["promote"]["permissions"]


def test_a_tag_publishes_a_pre_release_and_leaves_latest_alone():
    """A tag is for the testing channel. `:latest` is what fresh installs pull
    and the stable channel reads GitHub's non-pre-releases, so neither moves
    before promote-release.yml says so."""
    wf = _workflow("server-release.yml")
    release = wf["jobs"]["release"]
    assert release["needs"] == ["build"]
    publish = [s for s in release["steps"] if "action-gh-release" in str(s.get("uses", ""))]
    assert publish[0]["with"]["prerelease"] is True
    assert publish[0]["with"]["make_latest"] is False
    for name, job in wf["jobs"].items():
        for step in job.get("steps", []):
            text = str(step.get("run", "")) + str(step.get("with", ""))
            assert "imagetools create" not in text and ":latest" not in text, f"{name} moves :latest"


def test_a_promotion_points_latest_at_the_signed_manifest_and_proves_it():
    """`:latest` must carry the version tag's DIGEST, or no signature covers it.
    With one single-platform source - the boot-smoked backend is a plain
    `docker push` - `imagetools create` wraps it in a new one-entry index by
    default: v2.29.0's backend `:latest` answered `cosign verify` with "no
    signatures found" while serving the signed bytes. `--prefer-index=false` is
    a carbon copy (reproduced against a local registry on 2026-10-31). Every
    `:latest` is verified under the TAG's release identity - the promotion's own
    ref is a branch - before the release is marked stable, and nothing moves
    before the refusal checks."""
    wf = _workflow("promote-release.yml")
    job = wf["jobs"]["promote"]
    assert job["permissions"] == {"contents": "write", "packages": "write"}
    assert job["env"]["TAG"] == "${{ inputs.tag }}"
    matrix = _workflow("server-release.yml")["jobs"]["build"]["strategy"]["matrix"]["include"]
    assert sorted(job["env"]["FH_RELEASE_IMAGES"].split()) == sorted(leg["image"] for leg in matrix)
    steps = job["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    checks = next(i for i, s in enumerate(steps) if s.get("id") == "checks")
    pin = next(i for i, r in enumerate(runs) if "imagetools inspect" in r)
    move = next(i for i, r in enumerate(runs) if "imagetools create" in r)
    verify = next(i for i, r in enumerate(runs) if '"${BASE}:latest"' in r and "cosign verify" in r)
    edit = next(i for i, r in enumerate(runs) if "gh release edit" in r)
    # Every image of the tag verified and pinned by digest BEFORE the first
    # `:latest` moves (audit B7-10), and `:latest` proven again afterwards.
    assert checks < pin < move < verify < edit
    assert [i for i, r in enumerate(runs) if "imagetools create" in r] == [move]
    assert "--prefer-index=false" in runs[move], "imagetools create would re-wrap a single manifest"
    assert '--tag "${BASE}:latest" "${BASE}@${DIGEST}"' in runs[move], "retag the verified digest, not the tag"
    identity = "https://github.com/${GITHUB_REPOSITORY}/.github/workflows/server-release.yml@refs/tags/${TAG}"
    assert f'IDENTITY="{identity}"' in runs[pin]
    assert '--certificate-identity "$IDENTITY" "${BASE}@${DIGEST}"' in runs[pin]
    assert f'IDENTITY="{identity}"' in runs[verify]
    assert '--certificate-identity "$IDENTITY" "${BASE}:latest"' in runs[verify]
    assert "github.ref" not in str(wf), "the promotion's ref is a branch, never the tag's identity"
    assert any(str(s.get("uses", "")).startswith("sigstore/cosign-installer@") for s in steps[:pin])
    assert "--prerelease=false --latest" in runs[edit]
    # Two overlapping promotions could leave `:latest` on the older tag.
    assert wf["concurrency"] == {"group": "promote-release", "cancel-in-progress": False}


def _promotion_checks(
    tmp_path,
    *,
    tag: str = "v2.36.0",
    exists: bool = True,
    draft: bool = False,
    prerelease: bool = True,
    age_h: float = 49,
    installed_h: float | None = 48.5,
    installed: str | None = None,
    skip: bool = False,
    reason: str = "",
    stable: tuple[str, ...] = ("v2.35.1",),
):
    """The promotion's refusal step against a fake `gh`. The release list also
    carries a newer client release, pre-release and draft, none of them the
    stable server release a promotion must beat."""
    import os
    import shutil
    import time

    bash = shutil.which("bash")
    assert bash
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "gh").write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        '  "release view") [ -n "$FAKE_RELEASE" ] || exit 1; printf \'%s\\n\' "$FAKE_RELEASE" ;;\n'
        '  "api --paginate") printf \'%s\\n\' "$FAKE_RELEASES" ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    (fake / "gh").chmod(0o755)
    published = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_h * 3600))
    releases = [{"tag_name": t, "draft": False, "prerelease": False} for t in stable] + [
        {"tag_name": "client-v9.9.9", "draft": False, "prerelease": False},
        {"tag_name": "v9.0.0", "draft": False, "prerelease": True},
        {"tag_name": "v9.1.0", "draft": True, "prerelease": False},
    ]
    if installed is None and installed_h is not None:
        installed = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - installed_h * 3600))
    out = tmp_path / "github_output"
    out.touch()
    summary = tmp_path / "step_summary"
    step = next(s for s in _workflow("promote-release.yml")["jobs"]["promote"]["steps"] if s.get("id") == "checks")
    assert step["env"]["INSTALLED_AT"] == "${{ inputs.installed_at }}"
    result = _run(
        [bash, "-c", step["run"]],
        {
            "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "TAG": tag,
            "SKIP_SOAK": "true" if skip else "false",
            "REASON": reason,
            "INSTALLED_AT": installed or "",
            "GITHUB_OUTPUT": str(out),
            "GITHUB_STEP_SUMMARY": str(summary),
            "FAKE_RELEASE": json.dumps({"isDraft": draft, "isPrerelease": prerelease, "publishedAt": published})
            if exists
            else "",
            "FAKE_RELEASES": json.dumps(releases),
        },
    )
    return result, out.read_text()


@pytest.mark.parametrize(
    ("kwargs", "refusal"),
    [
        pytest.param({"tag": "v2.36"}, "must be vX.Y.Z", id="not-a-version"),
        pytest.param({"tag": "v2.36.0-rc1"}, "must be vX.Y.Z", id="suffix"),
        pytest.param({"tag": "client-v1.7.0"}, "must be vX.Y.Z", id="client-tag"),
        pytest.param({"exists": False}, "has no GitHub release", id="no-release"),
        pytest.param({"draft": True}, "is a draft", id="draft"),
        pytest.param({"prerelease": False}, "is not a pre-release", id="already-stable"),
        pytest.param({"installed_h": 47}, "the soak is 48 h", id="soak-not-over"),
        # B7-16: published days ago, but the testing host has run it one hour.
        pytest.param({"age_h": 100, "installed_h": 1}, "run on the testing host for 1 h", id="installed-late"),
        pytest.param({"installed_h": None}, "installed_at is required", id="no-install-time"),
        pytest.param({"installed_h": 50}, "before v2.36.0 was published", id="installed-before-publication"),
        pytest.param({"installed_h": -2}, "in the future", id="installed-in-the-future"),
        pytest.param({"installed": "yesterday"}, "must be a UTC time", id="not-a-time"),
        pytest.param({"installed": "2026-12-07T03:41"}, "must be a UTC time", id="no-zone"),
        pytest.param({"age_h": 1, "skip": True}, "needs a reason", id="skip-without-reason"),
        pytest.param({"age_h": 1, "skip": True, "reason": "  "}, "needs a reason", id="blank-reason"),
        pytest.param({"skip": True}, "needs a reason", id="skip-without-reason-after-soak"),
        pytest.param({"tag": "v2.35.0"}, "not newer than the stable v2.35.1", id="older-than-stable"),
        pytest.param({"tag": "v2.9.0", "stable": ("v2.10.0",)}, "not newer than the stable v2.10.0", id="numeric"),
    ],
)
def test_a_promotion_is_refused_before_anything_moves(tmp_path, kwargs, refusal):
    result, output = _promotion_checks(tmp_path, **kwargs)
    assert result.returncode != 0
    assert "::error::" in result.stdout and refusal in result.stdout, result.stdout + result.stderr
    assert output == ""


@pytest.mark.parametrize(
    ("kwargs", "skipped"),
    [
        pytest.param({}, "false", id="soaked"),
        pytest.param(
            {"age_h": 1, "installed_h": None, "skip": True, "reason": "fixes a data-loss bug"},
            "true",
            id="skip-with-reason",
        ),
        pytest.param(
            {"age_h": 100, "installed_h": 1, "skip": True, "reason": "fixes a data-loss bug"},
            "true",
            id="skip-a-short-soak-with-reason",
        ),
        pytest.param(
            {"installed": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(time.time() - 48.5 * 3600))},
            "false",
            id="minutes-only",
        ),
        pytest.param({"tag": "v2.10.0", "stable": ("v2.9.0",)}, "false", id="numeric"),
        pytest.param({"stable": ()}, "false", id="no-stable-yet"),
    ],
)
def test_a_soaked_or_justified_pre_release_newer_than_stable_is_promoted(tmp_path, kwargs, skipped):
    result, output = _promotion_checks(tmp_path, **kwargs)
    assert result.returncode == 0, result.stdout + result.stderr
    assert output == f"soak_skipped={skipped}\n"


def test_a_skipped_soak_is_recorded_on_the_release_and_the_run():
    step = next(
        s
        for s in _workflow("promote-release.yml")["jobs"]["promote"]["steps"]
        if "gh release edit" in str(s.get("run", ""))
    )
    assert step["env"]["SOAK_SKIPPED"] == "${{ steps.checks.outputs.soak_skipped }}"
    assert step["env"]["REASON"] == "${{ inputs.reason }}"
    run = step["run"]
    assert "${REASON}" in run and "--notes-file body.md" in run and '>> "$GITHUB_STEP_SUMMARY"' in run


def _fake_bin(tmp_path, name: str, script: str) -> Path:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / name).write_text("#!/bin/sh\n" + script)
    (fake / name).chmod(0o755)
    return fake


def _gate_step():
    steps = _workflow("server-release.yml")["jobs"]["gate"]["steps"]
    return next(s for s in steps if "gh release view" in str(s.get("run", "")))


@pytest.mark.parametrize(
    ("event", "gh", "refusal"),
    [
        pytest.param("workflow_dispatch", "exit 9\n", "would re-publish it", id="dispatch-on-the-tag"),
        pytest.param("push", "echo '{}'\n", "already published", id="re-run-after-release"),
        pytest.param("push", "echo 'HTTP 502' >&2; exit 1\n", "could not ask GitHub", id="gh-error-fails-closed"),
        pytest.param("push", "echo 'release not found' >&2; exit 1\n", None, id="first-push"),
    ],
)
def test_a_published_release_tag_is_never_rebuilt(tmp_path, event, gh, refusal):
    """A dispatch on a tag ref or a re-run signed under refs/tags/vX.Y.Z, which
    the verifiers accept, re-pushed all five images under new digests and turned
    a promoted release back into a pre-release (audit B7-09, I1-11)."""
    import os
    import shutil

    bash = shutil.which("bash")
    assert bash
    step = _gate_step()
    assert step["if"] == "startsWith(github.ref, 'refs/tags/v')"
    fake = _fake_bin(tmp_path, "gh", gh)
    result = _run(
        [bash, "-c", step["run"]],
        {
            "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF_NAME": "v2.36.0",
        },
        cwd=tmp_path,
    )
    if refusal is None:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode != 0
        assert "::error::" in result.stdout and refusal in result.stdout, result.stdout + result.stderr


def test_every_release_job_waits_for_the_gate():
    jobs = _workflow("server-release.yml")["jobs"]

    def needs(name: str) -> set[str]:
        direct = jobs[name].get("needs", [])
        direct = [direct] if isinstance(direct, str) else direct
        return set(direct).union(*(needs(n) for n in direct)) if direct else set()

    assert all("gate" in needs(name) for name in jobs if name != "gate")


@pytest.mark.parametrize("workflow", ["server-release.yml", "promote-release.yml"])
def test_no_run_script_interpolates_an_expression(workflow):
    """`${{ }}` inside `run:` is pasted into the script before bash parses it;
    tag-derived values reach scripts through `env:` instead (audit B7-09)."""
    for job in _workflow(workflow)["jobs"].values():
        for step in job.get("steps", []):
            assert "${{" not in str(step.get("run", "")), step.get("name")


def test_latest_moves_every_verified_digest_and_retries_a_registry_error(tmp_path):
    """A 5xx on the third image left backend and worker `:latest` on the new tag
    and the rest on the old one (audit B7-10). Each create is retried, and a
    `docker` that reads stdin cannot swallow the rest of the digest list."""
    import os
    import shutil

    bash = shutil.which("bash")
    assert bash
    step = next(
        s
        for s in _workflow("promote-release.yml")["jobs"]["promote"]["steps"]
        if "imagetools create" in str(s.get("run", ""))
    )
    calls = tmp_path / "calls"
    fake = _fake_bin(
        tmp_path,
        "docker",
        f'cat >/dev/null\necho "$*" >> {calls}\n'
        f'n=$(grep -c "fileheron-frontend@" {calls}); case "$*" in *fileheron-frontend@*) [ "$n" -ge 2 ] || exit 1;; esac\n',
    )
    _fake_bin(tmp_path, "sleep", "exit 0\n")
    images = ["fileheron-backend", "fileheron-worker", "fileheron-frontend"]
    (tmp_path / "digests").write_text("".join(f"{img} sha256:{str(i) * 64}\n" for i, img in enumerate(images)))
    result = _run(
        [bash, "-c", step["run"]],
        {
            "PATH": f"{fake}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "GITHUB_REPOSITORY_OWNER": "Owner",
            "TAG": "v2.36.0",
        },
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = calls.read_text().splitlines()
    assert len(lines) == 4  # the frontend's first attempt failed
    for i, img in enumerate(images):
        assert (
            f"--tag ghcr.io/owner/{img}:latest ghcr.io/owner/{img}@sha256:{str(i) * 64}" in lines[-1 if i == 2 else i]
        )
