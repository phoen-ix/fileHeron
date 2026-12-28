"""`scripts/language_report.py` lists what a language still lacks in the web
app, the server and the desktop app (promotion analysis F-032: adding a
language touched about twenty places, and most of them said nothing).

Run here for every complete language, it is also the check that none of the
three parts has fallen behind English.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app import languages

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "language_report.py"

pytestmark = pytest.mark.skipif(not _SCRIPT.is_file(), reason="needs the repository checkout, not only backend/")


def _run(*args: str) -> subprocess.CompletedProcess:
    # From a foreign cwd: the script finds the files from its own location.
    return subprocess.run(  # noqa: S603 - our own script, arguments from this file
        [sys.executable, str(_SCRIPT), *args], capture_output=True, text=True, cwd="/", check=False
    )


@pytest.mark.parametrize(
    "code", [c for c, lang in languages.LANGUAGES.items() if lang.complete and c != languages.BASE]
)
def test_a_complete_language_lacks_nothing_anywhere(code):
    out = _run(code, "--strict")
    assert out.returncode == 0, out.stdout[-3000:]
    assert f"{code}: nothing missing." in out.stdout
    # It looked at all three parts, and found texts in each.
    for part in ("web app:", "server mails:", "server subjects.json:", "server phrases.json:", "desktop app:"):
        assert part in out.stdout
    assert " 0 of " not in out.stdout


def test_a_language_that_does_not_exist_yet_is_listed_not_refused():
    out = _run("fr")
    assert out.returncode == 0  # a report, not a gate ...
    assert "fr: " in out.stdout and "missing in all." in out.stdout
    assert "missing  fr/invite.txt.j2" in out.stdout
    assert _run("fr", "--strict").returncode == 1  # ... unless asked to be one


def test_anything_but_a_language_code_prints_the_usage():
    for bad in ((), ("../../etc",), ("de", "en")):
        out = _run(*bad)
        assert out.returncode == 2 and "language_report.py" in out.stdout
