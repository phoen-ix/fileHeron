"""Tiny dict-based translation layer (v0.8.0).

Why not gettext / Babel: those want .po files + a compilation step;
the build is PyInstaller + Windows .exe and the surface is small. A
JSON-per-locale dict + ``t(key, **kwargs)`` covers what we need with
no extra deps.

Conventions:
- Keys are dotted namespaces mirroring the SPA where possible -
  ``login.sign_in``, ``share_detail.edit_expiry``, ``common.ok``.
- Values are Python ``str.format``-style templates: ``"Hello {name}"``.
- Missing key in the active locale → fall back to English. Missing in
  English → return the key (loud failure mode; tests pin against it).
- Boot order: ``set_locale(code)`` once at startup with the user's
  ``users.locale`` from ``/me``; subsequent calls flip locale +
  reload. The Settings dialog re-packs after a swap so labels update.

Languages (v1.8.0): ``LANGUAGES`` is the client's ONE list - the language
picker, what counts as supported and the first-start language are read from
it, so a new language is one entry and its file. A language with two forms of
address (German "Sie" / "du") keeps the informal wording as an OVERLAY file
(``de-du.json``) holding only the texts that differ; a lookup goes overlay,
language, English. The same fall-through lets a new language start partial.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_log = logging.getLogger("fileheron_client.i18n")

FORMAL = "formal"
INFORMAL = "informal"


@dataclass(frozen=True)
class Language:
    code: str
    # Its own name, as the picker shows it.
    name: str
    # The overlay file with the informal wording, and what the picker calls
    # the two forms. None: the language has one form of address.
    informal: str | None = None
    formal_name: str | None = None
    informal_name: str | None = None


LANGUAGES: tuple[Language, ...] = (
    Language("en", "English"),
    Language("de", "Deutsch", informal="de-du", formal_name="Deutsch (Sie)", informal_name="Deutsch (du)"),
)

_DEFAULT_LOCALE = LANGUAGES[0].code
_SUPPORTED = tuple(lang.code for lang in LANGUAGES)


def choices() -> list[tuple[str, str, str | None]]:
    """What a language picker offers, as (label, locale, formality): one entry
    per language, two where a language has two forms of address."""
    out: list[tuple[str, str, str | None]] = []
    for lang in LANGUAGES:
        if lang.informal:
            out.append((lang.formal_name or lang.name, lang.code, FORMAL))
            out.append((lang.informal_name or lang.name, lang.code, INFORMAL))
        else:
            out.append((lang.name, lang.code, None))
    return out


def system_locale() -> str:
    """The language of this computer, if the client has it; else English.

    Used on the very first start, before any sign-in has told the client the
    account's language: the window opened in English on a German Windows."""
    tag = ""
    if sys.platform == "win32":
        try:
            import ctypes
            import locale as _locale

            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
            tag = _locale.windows_locale.get(lang_id, "")
        except Exception:
            tag = ""
    if not tag:
        tag = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    code = tag.replace("-", "_").split("_")[0].lower()
    return code if code in _SUPPORTED else _DEFAULT_LOCALE


_LOCALES_DIR = Path(__file__).resolve().parent / "locales"

# Module-global state - the UI is single-threaded under Tk so a global
# is the simplest dispatch. Re-entrancy isn't a concern; the only
# writer is set_locale, called from the Tk main thread.
_active: str = _DEFAULT_LOCALE
_formality: str = FORMAL
_active_table: dict[str, Any] = {}
_overlay_table: dict[str, Any] = {}
_fallback_table: dict[str, Any] = {}


def _load(code: str) -> dict[str, Any]:
    path = _LOCALES_DIR / f"{code}.json"
    if not path.is_file():
        _log.warning("locale file missing: %s - falling back to %s", path, _DEFAULT_LOCALE)
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        _log.exception("locale parse failed: %s: %s", path, e)
        return {}


def set_locale(code: str, formality: str | None = None) -> None:
    """Switch the active locale. Idempotent. Loads the fallback (en)
    table once; reloads the active table every call so a re-set
    re-reads from disk (useful for dev iteration).

    ``formality`` picks the form of address where the language has two;
    ``None`` keeps the one in force (formal until something says otherwise)."""
    global _active, _formality, _active_table, _overlay_table, _fallback_table
    code = (code or "").lower()
    if code not in _SUPPORTED:
        _log.info("unsupported locale %r - using %s", code, _DEFAULT_LOCALE)
        code = _DEFAULT_LOCALE
    if formality in (FORMAL, INFORMAL):
        _formality = formality
    _active = code
    _active_table = _load(code)
    lang = next(lang for lang in LANGUAGES if lang.code == code)
    _overlay_table = _load(lang.informal) if lang.informal and _formality == INFORMAL else {}
    if not _fallback_table:
        _fallback_table = _load(_DEFAULT_LOCALE)


def current() -> tuple[str, str]:
    """(locale, formality) in force."""
    return _active, _formality


def _find(key: str) -> Any:
    """Overlay, language, English - the first that has the key."""
    for table in (_overlay_table, _active_table, _fallback_table):
        found = _lookup(table, key)
        if found is not None:
            return found
    return None


def _lookup(table: dict[str, Any], dotted: str) -> Any:
    """Walk a dotted key through a nested dict. Returns None on miss."""
    node: Any = table
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
        if node is None:
            return None
    return node


def has(key: str) -> bool:
    """Whether `key` resolves to a string in the active locale or its English
    fallback - exactly when `t(key)` would not return the raw key.

    Used by ApiError.localized: an unknown backend code must fall through to
    the server's own text rather than render a raw key. (It used to say "not
    the fallback" while checking it, and to lazy-load on a table that is never
    None - both dead, audit 2026-11-08.)"""
    return isinstance(_find(key), str)


def t(key: str, **kwargs: Any) -> str:
    """Resolve ``key`` (dotted) through the active locale, falling
    back to English on miss. ``kwargs`` are passed to ``str.format``.

    A missing English key returns the key itself (with a log line) so
    bugs show up loudly rather than silently rendering empty
    strings. ``tests/test_i18n.py`` asserts every t() callsite has a
    matching key, so this should only fire during dev iteration.

    The log lines carry the caller (``stack_info``), never the key: CodeQL
    takes a key such as ``tabs.secrets`` for a secret.
    """
    val = _find(key)
    if val is None:
        _log.warning("i18n: text missing in both %s and %s", _active, _DEFAULT_LOCALE, stack_info=True)
        return key
    if not isinstance(val, str):
        _log.warning("i18n: a group of texts, not a text", stack_info=True)
        return key
    if kwargs:
        try:
            return val.format(**kwargs)
        except (KeyError, IndexError) as e:
            _log.warning("i18n: format failed: %r", e, stack_info=True)
            return val
    return val


def role_label(role: str | None) -> str:
    """A role's name in the active language ("Kunde"); the role's own word for
    one this client does not know."""
    key = f"roles.{role}"
    return t(key) if role and has(key) else (role or "")
