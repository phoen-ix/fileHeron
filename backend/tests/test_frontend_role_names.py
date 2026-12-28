"""A person's role is shown by its name, never by its code.

Twelve pages printed `{{ u.role }}` - "client", "employee", "admin" - beside
a name: the recipient list, the share page, the users, groups, tokens,
quarantine and file-history pages. On a German page that is an English code
word where the reader expects "Kunde" or "Mitarbeiter", which the language
files have always carried (`account.role.*`). Checked over EVERY .vue file,
so a new page is held to it too.
"""

from __future__ import annotations

import json
import pathlib
import re

from app.models.user import UserRole

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"

# An interpolation whose whole expression is a path ending in ...role:
# {{ u.role }}, {{ inv.target_role }}, {{ auth.user?.role }}.
_RAW_ROLE = re.compile(r"\{\{\s*[\w.?]*role\s*\}\}")


def _raw_roles(src: str) -> list[str]:
    return _RAW_ROLE.findall(src)


def test_no_page_prints_a_role_as_its_code() -> None:
    found = {
        str(vue.relative_to(FRONTEND)): hits
        for vue in sorted(FRONTEND.rglob("*.vue"))
        if (hits := _raw_roles(vue.read_text()))
    }
    assert not found, f"print the role's name, t(`account.role.${{x.role}}`), not its code: {found}"


def test_the_scan_sees_the_three_shapes_it_was_written_for() -> None:
    assert _raw_roles("<span>{{ u.role }}</span>") == ["{{ u.role }}"]
    assert _raw_roles("<dd>{{ inv.target_role }}</dd>") == ["{{ inv.target_role }}"]
    assert _raw_roles("<b>{{ auth.user?.role }}</b>") == ["{{ auth.user?.role }}"]
    assert _raw_roles("<b>{{ t(`account.role.${u.role}`) }}</b>") == []


# An <option> whose text is its own value: `<option value="client">client</option>`.
_OPTION_SHOWS_ITS_VALUE = re.compile(r'<option\s+value="([a-z_]+)"\s*>\s*\1\s*</option>')


def test_no_option_shows_its_stored_value() -> None:
    """The role and file-state pickers listed the stored words - "client",
    "ready_unscanned" - as their options, on the German pages too."""
    found = {
        str(vue.relative_to(FRONTEND)): hits
        for vue in sorted(FRONTEND.rglob("*.vue"))
        if (hits := _OPTION_SHOWS_ITS_VALUE.findall(vue.read_text()))
    }
    assert not found, f"an option shows a translated name, not its value: {found}"
    assert _OPTION_SHOWS_ITS_VALUE.findall('<option value="client">client</option>') == ["client"]
    assert not _OPTION_SHOWS_ITS_VALUE.findall("<option value=\"client\">{{ t('account.role.client') }}</option>")


def test_every_role_has_a_name_in_every_language() -> None:
    books = [b for b in sorted((FRONTEND / "i18n" / "locales").glob("*.json")) if "-" not in b.stem]
    assert len(books) >= 2, "found fewer than two language files - nothing was checked"
    for book in books:  # an overlay (de-du) holds only what differs from its language
        names = json.loads(book.read_text())["account"]["role"]
        assert {r.value for r in UserRole} <= set(names), book.name
