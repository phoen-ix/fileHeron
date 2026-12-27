"""An advisory the dependency audit is told to ignore stays a dated, narrow
exception.

`pip-audit --ignore-vuln` is silent for ever once written: the advisory keeps
being skipped after a fixed release appears, and after the code starts calling
the affected function. Each exception is therefore granted for ONE locked
version and names the API whose absence is its reason; a bump of the package or
a first use of that API fails here, where someone has to look again.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_CI = _ROOT / ".github" / "workflows" / "ci.yml"
_LOCK = _ROOT / "backend" / "requirements.lock"
_SHIPPED_CODE = (_ROOT / "backend" / "app", _ROOT / "backend" / "scripts")

# advisory -> (package, the locked version it was read against, the API it needs)
_EXCEPTIONS = {
    "GHSA-rr9w-vmjp-9cg9": ("pillow", "13.0.0", "ImageMath"),
}


def _ignored() -> list[str]:
    return re.findall(r"--ignore-vuln[ =](\S+)", _CI.read_text(encoding="utf-8"))


def _locked(package: str) -> str | None:
    found = re.search(rf"^{re.escape(package)}==(\S+)", _LOCK.read_text(encoding="utf-8"), re.MULTILINE)
    return found.group(1) if found else None


def test_every_ignored_advisory_is_a_recorded_exception() -> None:
    assert sorted(_ignored()) == sorted(_EXCEPTIONS)


def test_an_exception_ends_when_its_package_moves() -> None:
    for advisory, (package, version, _api) in _EXCEPTIONS.items():
        assert _locked(package) == version, (
            f"{package} is no longer locked at {version}: drop the {advisory} exception from ci.yml "
            "if the new version fixes it, or read the advisory again and record the new version here"
        )


def test_the_shipped_code_does_not_call_what_an_exception_excuses() -> None:
    sources = [p for root in _SHIPPED_CODE for p in root.rglob("*.py")]
    assert len(sources) > 100, "vacuity guard: the shipped code was not found"
    for advisory, (package, _version, api) in _EXCEPTIONS.items():
        users = [str(p.relative_to(_ROOT)) for p in sources if api in p.read_text(encoding="utf-8")]
        assert not users, f"{users} use {package}'s {api}, which {advisory} is about: the exception no longer holds"
