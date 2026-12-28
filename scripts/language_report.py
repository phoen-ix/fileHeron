#!/usr/bin/env python3
"""What a language still lacks, in all three parts of file:Heron.

    python3 scripts/language_report.py de            # the report
    python3 scripts/language_report.py fr --strict   # exit 1 if anything is missing

For the language's code it lists, against English:

- web app      frontend/src/i18n/locales/<code>.json        missing texts
- server       backend/app/templates/email/<code>/           missing mails, subjects, phrases
- desktop app  client/src/fileheron_client/locales/<code>.json   missing texts

and, as a hint rather than a fault, the texts that read exactly like the
English ones (a name or a placeholder is the same in every language; a
sentence usually is not). A missing text is not an error at run time: every
part falls back to English text by text, which is what lets a new language
start out partial. See docs/adding-a-language.md.

No dependencies: it reads the files, it does not import the app.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "frontend" / "src" / "i18n" / "locales"
MAIL = ROOT / "backend" / "app" / "templates" / "email"
CLIENT = ROOT / "client" / "src" / "fileheron_client" / "locales"
BASE = "en"


def _leaves(tree: object, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(tree, dict):
        for key, value in tree.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, dict):
                out.update(_leaves(value, path))
            else:
                out[path] = str(value)
    return out


def _book(path: Path) -> dict[str, str]:
    return _leaves(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else {}


def _is_a_sentence(text: str) -> bool:
    """Worth translating: at least two words once placeholders are gone."""
    words = re.findall(r"[^\W\d_]{2,}", re.sub(r"\{[^}]*\}|\[[A-Z_]+\]", " ", text))
    return len(words) >= 2


def _texts(name: str, base: dict[str, str], own: dict[str, str]) -> tuple[list[str], list[str]]:
    missing = sorted(set(base) - set(own))
    same = sorted(key for key, text in own.items() if base.get(key) == text and _is_a_sentence(text))
    print(f"\n{name}: {len(own)} of {len(base)} texts, {len(missing)} missing, {len(same)} read like the English")
    for key in missing:
        print(f"  missing  {key}")
    for key in same:
        print(f"  same     {key} = {own[key].splitlines()[0][:70]}")
    return missing, same


def report(code: str) -> int:
    """Print the report; return how many things are missing."""
    missing = 0

    web_missing, _ = _texts("web app", _book(WEB / f"{BASE}.json"), _book(WEB / f"{code}.json"))
    missing += len(web_missing)

    base_dir, own_dir = MAIL / BASE, MAIL / code
    templates = sorted(p.name for p in base_dir.glob("*.j2"))
    absent = [name for name in templates if not (own_dir / name).is_file()]
    print(f"\nserver mails: {len(templates) - len(absent)} of {len(templates)} files, {len(absent)} missing")
    for name in absent:
        print(f"  missing  {code}/{name}")
    missing += len(absent)
    for book in ("subjects.json", "phrases.json"):
        book_missing, _ = _texts(f"server {book}", _book(base_dir / book), _book(own_dir / book))
        missing += len(book_missing)

    client_missing, _ = _texts("desktop app", _book(CLIENT / f"{BASE}.json"), _book(CLIENT / f"{code}.json"))
    missing += len(client_missing)

    print(f"\n{code}: {missing} missing in all." if missing else f"\n{code}: nothing missing.")
    return missing


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1 or not re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]+)?", args[0]):
        print(__doc__)
        return 2
    missing = report(args[0])
    return 1 if missing and "--strict" in argv else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
