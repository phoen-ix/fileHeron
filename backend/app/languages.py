"""The server's ONE list of languages, and the two forms of address.

A language was written out as "en or de" by hand in a dozen places - the setup
schema, the legal pages' fields, the mail footer, the date format, the template
editor's labels - so a third one meant finding them all, and most said nothing
when missed (promotion analysis F-032). Everything that depends on the set of
languages reads it from here; `tests/test_languages_one_list.py` keeps it so.

The set itself is `models.user.Locale`: what an account's `locale` column may
hold. An older release reads that column through the same enum and cannot load
a value it does not know, so a language is a release, never a setting.

**Form of address.** German says "Sie" or "du". That is not a second language
but a second wording of some texts, so it is stored beside the language
(`users.formality`, NULL = the instance's default) and served as an OVERLAY: the
informal texts live in their own directory or file (`de-du`) holding only what
differs, and everything else falls through to the language itself, then to
English. The same fall-through is what lets a new language start out partial.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models.user import Locale

FORMAL = "formal"
INFORMAL = "informal"
FORMALITIES = (FORMAL, INFORMAL)

# What every chain ends on: the language every text exists in.
BASE = Locale.en.value


@dataclass(frozen=True)
class Language:
    code: str
    # Its own name, as a picker shows it.
    name: str
    # Babel's locale for dates and numbers. German dates are written the same
    # in Austria and Germany; the German month names are the owner's choice.
    babel: str
    # The overlay holding the informal wording, and how a picker names the two
    # forms. None: the language has one form of address.
    informal: str | None = None
    formal_name: str | None = None
    informal_name: str | None = None
    # False while a language is being added: its missing mails and texts fall
    # through to English, and the checks that demand every file list what is
    # still missing instead of failing (`docs/adding-a-language.md`).
    complete: bool = True


LANGUAGES: dict[str, Language] = {
    Locale.en.value: Language(code="en", name="English", babel="en_US"),
    Locale.de.value: Language(
        code="de",
        name="Deutsch",
        babel="de_DE",
        informal="de-du",
        formal_name="Deutsch (Sie)",
        informal_name="Deutsch (du)",
    ),
}

CODES: tuple[str, ...] = tuple(LANGUAGES)


def code_of(locale: Locale | str | None) -> str:
    """The language code of a stored locale, a message locale (`de-du`) or
    anything else; English for what is not a language here."""
    raw = locale.value if isinstance(locale, Locale) else (locale or "")
    if raw in LANGUAGES:
        return raw
    for lang in LANGUAGES.values():
        if lang.informal == raw:
            return lang.code
    return BASE


def message_locale(locale: Locale | str | None, formality: str | None) -> str:
    """The wording a person reads: the language, or its informal overlay."""
    lang = LANGUAGES[code_of(locale)]
    return lang.informal if formality == INFORMAL and lang.informal else lang.code


def chain(message_locale_code: str) -> tuple[str, ...]:
    """Where a text is looked for, in order: the informal overlay if that is
    what is read, the language, English. Never the same place twice."""
    code = code_of(message_locale_code)
    lang = LANGUAGES[code]
    places = [message_locale_code] if message_locale_code == lang.informal else []
    places += [code, BASE]
    return tuple(dict.fromkeys(places))


def babel_of(locale: Locale | str | None) -> str:
    return LANGUAGES[code_of(locale)].babel


def picker() -> list[dict[str, str | None]]:
    """What a language picker offers: one entry per language, two where a
    language has two forms of address."""
    out: list[dict[str, str | None]] = []
    for lang in LANGUAGES.values():
        if lang.informal:
            out.append({"locale": lang.code, "formality": FORMAL, "name": lang.formal_name})
            out.append({"locale": lang.code, "formality": INFORMAL, "name": lang.informal_name})
        else:
            out.append({"locale": lang.code, "formality": None, "name": lang.name})
    return out
