"""H4: the backend reduces every client-supplied filename to a safe leaf, so a
path-traversal payload can never be persisted (defense-in-depth protecting the
desktop 'Save all', ZIP entry names, and Content-Disposition).

C1-09: it also drops the bidi formatting characters, which reorder what a name
SHOWS - `Rechnung_2026<U+202E>fdp.exe` reads `Rechnung_2026exe.pdf` in the share
list, a mail, a ZIP and the desktop client alike."""

from __future__ import annotations

import pytest

from app.services.file import safe_original_filename


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\Windows\\System32\\evil.bat", "evil.bat"),
        ("/abs/path/report.pdf", "report.pdf"),
        ("normal.txt", "normal.txt"),
        ("..", "file"),
        (".", "file"),
        ("", "file"),
        ("a/b/c/", "file"),
        ("with\x00nul.txt", "withnul.txt"),
        (".gitignore", ".gitignore"),
        ("archive.tar.gz", "archive.tar.gz"),
    ],
)
def test_safe_original_filename(raw, expected):
    assert safe_original_filename(raw) == expected


# Written out, not read from the code: U+061C, U+200E/F, U+202A-E, U+2066-9.
BIDI_FORMATTING = [
    "\u061c",
    "\u200e",
    "\u200f",
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
]


def test_a_right_to_left_override_cannot_disguise_the_extension():
    assert safe_original_filename("Rechnung_2026\u202efdp.exe") == "Rechnung_2026fdp.exe"


@pytest.mark.parametrize("ch", BIDI_FORMATTING, ids=lambda ch: f"U+{ord(ch):04X}")
def test_every_bidi_formatting_character_is_dropped(ch):
    assert safe_original_filename(f"a{ch}b.txt") == "ab.txt"


@pytest.mark.parametrize(
    "name",
    [
        "\U0001f469\u200d\U0001f4bb notes.txt",  # ZWJ: one emoji, not two
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645.pdf",  # ZWNJ shapes Persian
    ],
    ids=["zwj-emoji", "zwnj-persian"],
)
def test_the_joiners_that_shape_a_name_are_kept(name):
    """U+200C/U+200D reorder nothing; dropping them would break real names."""
    assert safe_original_filename(name) == name
