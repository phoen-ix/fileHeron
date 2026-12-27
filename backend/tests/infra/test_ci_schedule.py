"""The dependency audit runs on a schedule, not only when code moves (audit
2026-12, I1-17).

ci.yml ran pip-audit and npm audit on pushes, PRs and the release gate only, so
an advisory published against a locked runtime dependency in a quiet week turned
nothing red. The weekly run is for the two jobs that watch something a push does
not change: `dependency-audit`, and `first-day`, which installs a published
release with the real installer - it fetches cosign fresh on every run, and a
new cosign left it unable to install any release while every suite stayed green
(2026-12). The test suites have nothing new to say without a push. Version
freshness is not CI's job here (`fleet outdated` / `fleet images`, outside the
repo; there is no update bot).
"""

from __future__ import annotations

from pathlib import Path

import yaml

_CI = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "ci.yml"
_SKIP_ON_SCHEDULE = "github.event_name != 'schedule'"


def _ci() -> dict:
    return yaml.safe_load(_CI.read_text(encoding="utf-8"))


def test_ci_runs_on_a_weekly_schedule() -> None:
    ci = _ci()
    triggers = ci.get("on", ci.get(True))  # YAML 1.1 reads a bare `on` key as True
    crons = [entry["cron"] for entry in triggers.get("schedule") or []]
    assert len(crons) == 1, crons
    minute, hour, dom, month, dow = crons[0].split()
    assert (dom, month) == ("*", "*") and dow.isdigit(), f"not weekly: {crons[0]}"


_ON_SCHEDULE = ("dependency-audit", "first-day")


def test_only_the_audit_and_the_first_day_check_run_on_the_schedule() -> None:
    jobs = _ci()["jobs"]
    for name in _ON_SCHEDULE:
        assert name in jobs
        assert _SKIP_ON_SCHEDULE not in str(jobs[name].get("if", "")), f"{name} must run on the schedule"
    others = {name: job.get("if") for name, job in jobs.items() if name not in _ON_SCHEDULE}
    assert others, "vacuity guard: ci.yml has no other job"
    assert all(cond == _SKIP_ON_SCHEDULE for cond in others.values()), others


def test_the_first_day_check_runs_the_real_installer_and_scripts() -> None:
    """Against stand-ins the installer could install no release and the restore
    passed under the wrong secret. The job must run the script, and the script
    the real install.sh, backup.sh and restore.sh - twice, the second time under
    another JWT_SECRET, expecting a refusal."""
    steps = _ci()["jobs"]["first-day"]["steps"]
    assert any("scripts/first_day_check.sh" in str(step.get("run", "")) for step in steps)
    script = (_CI.parents[2] / "scripts" / "first_day_check.sh").read_text(encoding="utf-8")
    assert 'bash "$ROOT/install.sh"' in script and "SHIM_REQUIRE_SIGNATURE" not in script
    assert "every image is signed for it by the release workflow" in script
    assert "bash scripts/backup.sh" in script and script.count("bash scripts/restore.sh") == 2
    assert "JWT_SECRET does not match" in script and "reported success" in script
    assert script.index("install.sh") < script.index("scripts/backup.sh") < script.index("scripts/restore.sh")


def test_the_weekly_run_shares_no_concurrency_group_with_a_push() -> None:
    """cancel-in-progress is on and the scheduled run is on main's ref: without
    the event in the group, the weekly audit would cancel a push's test run."""
    concurrency = _ci()["concurrency"]
    assert concurrency.get("cancel-in-progress") is True
    assert "github.event_name" in concurrency["group"], concurrency
