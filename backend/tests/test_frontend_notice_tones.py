"""A notice or a badge asks only for a tone the stylesheet has.

`.fh-notice` took its look from `data-tone` and `.fh-pill` from `data-state`,
and the pages had grown names no rule answered: 21 warnings said `warn` or
`warning`, five error messages said `danger`, and the Scheduled tasks page set
`data-tone` on a badge, which reads `data-state`. Each rendered as a plain grey
box - a warning before publishing a public link, a failed task's badge - and
the admin route sweep, which looks for `.fh-notice[data-tone="error"]`, could
not see the five errors at all.

Read from global.css and every .vue file, so a new page is held to it. It
lives here for the reason test_frontend_table_layout.py gives: vitest serves a
stylesheet as an empty string.
"""

from __future__ import annotations

import pathlib
import re

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
VUE = sorted(FRONTEND.rglob("*.vue"))
GLOBAL_CSS = (FRONTEND / "styles" / "global.css").read_text()

# The plain box, asked for by name: nothing to style.
PLAIN_NOTICE_TONES = {"info", "muted"}

_ATTRS = r'(?:[^>"]|"[^"]*")*'
_TAG = re.compile(rf"<[a-zA-Z][\w-]*\b{_ATTRS}>")
# A literal a choice can end on: `a === 'x' ? 'active' : 'warn'` gives active
# and warn, never the 'x' it compares with.
_CHOSEN = re.compile(r"[?:]\s*'([a-z_]+)'")


def _styled(selector: str, attribute: str) -> set[str]:
    return set(re.findall(rf"\.{selector}\[{attribute}='([a-z_]+)'\]", GLOBAL_CSS))


def _class_of(tag: str) -> str:
    found = re.search(r'\sclass="([^"]*)"', tag)
    return found.group(1) if found else ""


def _asked(tag: str, attribute: str) -> set[str]:
    """The values a tag can give `attribute`: its literal, or what a bound
    expression that is a plain choice between literals can end on."""
    literal = re.search(rf'\s{attribute}="([a-z_]+)"', tag)
    if literal:
        return {literal.group(1)}
    bound = re.search(rf'\s:{attribute}="([^"]*)"', tag)
    if bound and "(" not in bound.group(1) and "[" not in bound.group(1):
        return set(_CHOSEN.findall(bound.group(1)))
    return set()


def _unknown(class_name: str, attribute: str, known: set[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for vue in VUE:
        for tag in _TAG.findall(vue.read_text()):
            if class_name in _class_of(tag).split():
                extra = _asked(tag, attribute) - known
                if extra:
                    out.setdefault(str(vue.relative_to(FRONTEND)), set()).update(extra)
    return out


def test_every_notice_tone_has_a_rule() -> None:
    styled = _styled("fh-notice", "data-tone")
    assert {"error", "warn", "success"} <= styled, "global.css lost a notice tone"
    unknown = _unknown("fh-notice", "data-tone", styled | PLAIN_NOTICE_TONES)
    assert not unknown, f"no rule in global.css answers these notice tones: {unknown}"


def test_every_badge_state_has_a_rule() -> None:
    styled = _styled("fh-pill", "data-state")
    assert {"active", "warn", "danger"} <= styled, "global.css lost a badge state"
    unknown = _unknown("fh-pill", "data-state", styled | {"muted"})
    assert not unknown, f"no rule in global.css answers these badge states: {unknown}"


def test_no_badge_asks_through_the_notices_attribute() -> None:
    wrong = [
        str(vue.relative_to(FRONTEND))
        for vue in VUE
        for tag in _TAG.findall(vue.read_text())
        if "fh-pill" in _class_of(tag).split() and "data-tone=" in tag
    ]
    assert not wrong, f"a badge reads data-state, not data-tone: {wrong}"


def test_the_scan_reads_literal_and_chosen_tones() -> None:
    assert _asked('<p class="fh-notice" data-tone="danger">', "data-tone") == {"danger"}
    assert _asked("""<div class="fh-notice" :data-tone="ok ? 'success' : 'danger'">""", "data-tone") == {
        "success",
        "danger",
    }
    assert _asked("""<span class="fh-pill" :data-state="s === 'sent' ? 'active' : 'danger'">""", "data-state") == {
        "active",
        "danger",
    }
    assert _asked('<span class="fh-pill" :data-state="pillFor(x)">', "data-state") == set()
    assert _class_of('<p v-if="a > b" class="fh-notice wide" data-tone="warn">') == "fh-notice wide"
