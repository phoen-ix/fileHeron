"""Texts the server words itself, in the reader's language.

A mail is a template per language, but some of what it shows was put together
in code as an English string and handed to the template as it was: "Chrome 135
on Windows", "unknown", "3 files (ZIP)", "The automatic update to v2.1.0
finished" - so a German mail carried English fragments, and an alert's subject
and headline were the alert's internal code (promotion analysis F-007, F-011,
F-038).

The code that knows the facts does not know the reader: one alert goes to every
admin, each with a language and a form of address of their own. So it hands
over a RECIPE - a phrase's key and its values - and the wording happens where
the reader is known (`email.render_email`, the receipt's download).

The phrases live beside the mails, one `phrases.json` per language directory
(`templates/email/<language>/`), and fall through like the mails do: informal
overlay, language, English (`languages.chain`). A phrase that exists in one
form only is `"key": "text {value}"`; one that counts is
`"key": {"one": "...", "other": "..."}`, chosen by the value `n`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import languages

_TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "templates" / "email"

# Where a payload keeps its recipes: `{field: {"key": ..., "args": {...}}}`.
# The field itself holds the English wording, for everything that reads a
# payload as it is (the webhook, the in-app row, an older release after a
# Rollback); only the reader's copy is re-worded.
RECIPES = "_phrases"

_BOOKS: dict[str, dict[str, Any]] = {}
for _lang in languages.LANGUAGES.values():
    for _place in filter(None, (_lang.code, _lang.informal)):
        _path = _TEMPLATE_ROOT / _place / "phrases.json"
        if _path.is_file():
            _BOOKS[_place] = json.loads(_path.read_text(encoding="utf-8"))


class _MissingIsEmpty(dict):
    def __missing__(self, key: str) -> str:
        return ""


def recipe(key: str, /, **args: Any) -> dict[str, Any]:
    """A phrase to be worded later. A value may itself be a recipe, a list of
    recipes (joined with "; "), or `moment(...)` for a time written the
    reader's way."""
    return {"key": key, "args": args}


def moment(value: Any) -> dict[str, Any]:
    """A point in time as a phrase's value: written in the reader's language
    and the site's time zone."""
    return {"at": value.isoformat() if hasattr(value, "isoformat") else str(value)}


def _is_recipe(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("key"), str)


def _entry(code: str, key: str) -> Any:
    for place in languages.chain(code):
        entry = (_BOOKS.get(place) or {}).get(key)
        if entry is not None:
            return entry
    return None


def has(key: str) -> bool:
    """Whether the phrase exists at all (English has every phrase)."""
    return key in (_BOOKS.get(languages.BASE) or {})


def text(code: str, key: str, /, *, tz: str | None = None, **args: Any) -> str:
    """The phrase `key` in the message locale `code` ("en", "de", "de-du")."""
    entry = _entry(code, key)
    if entry is None:
        # A key no language has is a bug, and its name is the most useful
        # thing left to print (tests/test_phrases.py requires every key used).
        return key
    if isinstance(entry, dict):
        entry = entry["one"] if args.get("n") == 1 else entry["other"]
    values: dict[str, Any] = {}
    for name, value in args.items():
        if _is_recipe(value):
            values[name] = text(code, value["key"], tz=tz, **(value.get("args") or {}))
        elif isinstance(value, list):
            values[name] = "; ".join(
                text(code, item["key"], tz=tz, **(item.get("args") or {})) if _is_recipe(item) else str(item)
                for item in value
            )
        elif isinstance(value, dict) and "at" in value:
            from .email_placeholders import format_dt_locale

            values[name] = format_dt_locale(value["at"], languages.code_of(code), tz)
        else:
            values[name] = "" if value is None else value
    try:
        return str(entry).format_map(_MissingIsEmpty(values))
    except IndexError, ValueError:
        return str(entry)


def say(payload: dict[str, Any], field: str, key: str, /, **args: Any) -> dict[str, Any]:
    """Put a phrase into `payload[field]`: its English wording now, and the
    recipe each reader's copy is worded from. Returns the payload."""
    payload[field] = text(languages.BASE, key, **args)
    payload.setdefault(RECIPES, {})[field] = recipe(key, **args)
    return payload


def localize(ctx: dict[str, Any], code: str, *, tz: str | None = None) -> dict[str, Any]:
    """`ctx` with every phrase it carries worded for the message locale `code`."""
    recipes = ctx.get(RECIPES)
    if not isinstance(recipes, dict) or not recipes:
        return ctx
    out = dict(ctx)
    for field, spec in recipes.items():
        if _is_recipe(spec):
            out[field] = text(code, spec["key"], tz=tz, **(spec.get("args") or {}))
    return out
