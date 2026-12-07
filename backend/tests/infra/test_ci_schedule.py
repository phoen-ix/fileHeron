"""The dependency audit runs on a schedule, not only when code moves (audit
2026-12, I1-17).

ci.yml ran pip-audit and npm audit on pushes, PRs and the release gate only, so
an advisory published against a locked runtime dependency in a quiet week turned
nothing red. The weekly run is for `dependency-audit` alone: the test suites
have nothing new to say without a push. Version freshness is not CI's job here
(`fleet outdated` / `fleet images`, outside the repo; there is no update bot).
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


def test_only_the_dependency_audit_runs_on_the_schedule() -> None:
    jobs = _ci()["jobs"]
    assert "dependency-audit" in jobs
    assert _SKIP_ON_SCHEDULE not in str(jobs["dependency-audit"].get("if", "")), "the audit must run on the schedule"
    others = {name: job.get("if") for name, job in jobs.items() if name != "dependency-audit"}
    assert others, "vacuity guard: ci.yml has no other job"
    assert all(cond == _SKIP_ON_SCHEDULE for cond in others.values()), others


def test_the_weekly_run_shares_no_concurrency_group_with_a_push() -> None:
    """cancel-in-progress is on and the scheduled run is on main's ref: without
    the event in the group, the weekly audit would cancel a push's test run."""
    concurrency = _ci()["concurrency"]
    assert concurrency.get("cancel-in-progress") is True
    assert "github.event_name" in concurrency["group"], concurrency
