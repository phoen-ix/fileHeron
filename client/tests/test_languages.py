"""The client's one list of languages, and German in both forms of address."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fileheron_client import i18n

LOCALES = Path(i18n.__file__).resolve().parent / "locales"


def _leaves(tree: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in tree.items():
        if isinstance(value, dict):
            out.update(_leaves(value, f"{prefix}{key}."))
        else:
            out[prefix + key] = value
    return out


def _book(name: str) -> dict[str, str]:
    return _leaves(json.loads((LOCALES / f"{name}.json").read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def _back_to_english():
    yield
    i18n.set_locale("en", i18n.FORMAL)


def test_the_list_of_languages_is_what_the_files_and_the_picker_follow():
    for lang in i18n.LANGUAGES:
        assert (LOCALES / f"{lang.code}.json").is_file(), lang.code
        if lang.informal:
            assert (LOCALES / f"{lang.informal}.json").is_file(), lang.informal
    assert i18n.choices() == [
        ("English", "en", None),
        ("Deutsch (Sie)", "de", i18n.FORMAL),
        ("Deutsch (du)", "de", i18n.INFORMAL),
    ]


def test_german_reads_formally_until_told_otherwise_and_the_overlay_falls_through():
    i18n.set_locale("de", i18n.FORMAL)
    assert i18n.t("secrets.empty.sent") == "Sie haben noch kein Geheimnis gesendet."
    i18n.set_locale("de", i18n.INFORMAL)
    assert i18n.t("secrets.empty.sent") == "Du hast noch kein Geheimnis gesendet."
    # A text that addresses nobody is not in the overlay: it is the language's.
    assert i18n.t("common.cancel") == "Abbrechen"
    # A change of language keeps the form in force; English has one form.
    i18n.set_locale("en")
    assert i18n.t("common.cancel") == "Cancel"
    i18n.set_locale("de")
    assert i18n.current() == ("de", i18n.INFORMAL)
    assert i18n.t("secrets.empty.sent").startswith("Du hast")


def test_the_overlay_holds_only_texts_the_language_has_and_only_where_they_differ():
    base, overlay, english = _book("de"), _book("de-du"), _book("en")
    assert set(base) == set(english)
    assert len(overlay) > 80
    placeholders = lambda text: sorted(re.findall(r"\{[^}]+\}", text))  # noqa: E731
    for key, text in overlay.items():
        assert key in base, key
        assert text != base[key], key
        assert placeholders(text) == placeholders(base[key]), key


def test_neither_form_borrows_the_others_pronouns():
    informal = re.compile(r"\b(du|dich|dir|dein|deine|deiner|deinem|deinen|deines)\b", re.IGNORECASE)
    for key, text in _book("de").items():
        assert not informal.search(re.sub(r"\{[^}]+\}", "", text)), f"{key}: {text}"
    formal = re.compile(r"\bIhnen\b|\bIhre[mnrs]?\b")
    for key, text in _book("de-du").items():
        assert not formal.search(text), f"{key}: {text}"


@pytest.mark.parametrize(
    "env, expected",
    [({"LANG": "de_AT.UTF-8"}, "de"), ({"LANG": "en_GB.UTF-8"}, "en"), ({"LANG": "fr_FR.UTF-8"}, "en"), ({}, "en")],
)
def test_the_first_start_uses_the_computers_language_if_the_client_has_it(monkeypatch, env, expected):
    monkeypatch.setattr(i18n.sys, "platform", "linux")
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert i18n.system_locale() == expected


def test_windows_is_asked_for_its_display_language(monkeypatch):
    import ctypes
    from types import SimpleNamespace

    monkeypatch.setattr(i18n.sys, "platform", "win32")
    # 0x0C07 is German (Austria).
    kernel32 = SimpleNamespace(GetUserDefaultUILanguage=lambda: 0x0C07)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False)
    assert i18n.system_locale() == "de"


def test_tabs_roles_and_the_calendar_are_translated():
    i18n.set_locale("de", i18n.FORMAL)
    assert [i18n.t(f"tabs.{name}") for name in ("inbox", "outbox", "new_share", "secrets")] == [
        "Empfangen",
        "Gesendet",
        "Neue Freigabe",
        "Geheimnisse",
    ]
    assert i18n.role_label("client") == "Kunde"
    assert i18n.role_label("auditor") == "auditor"  # a role this client does not know
    assert i18n.t("calendar.month.1") == "Januar" and i18n.t("calendar.month.3") == "März"
    assert [i18n.t(f"calendar.weekday.{d}") for d in ("mon", "sun")] == ["Mo", "So"]
    for lang in ("en", "de"):
        book = _book(lang)
        assert all(f"calendar.month.{m}" in book for m in range(1, 13))


# ---- what the same release changed beside the languages ------------------------------


def _item(i: int):
    from types import SimpleNamespace

    return SimpleNamespace(id=f"s{i}")


def test_load_more_appends_the_next_page_without_repeating_a_row():
    """Each list stopped at its newest 200 entries with no way to the older
    ones (promotion analysis F-043)."""
    from fileheron_client.ui.share_format import has_more, merge_page

    first = [_item(i) for i in range(3)]
    assert merge_page([_item(9)], first, 1) == first  # page 1 replaces
    # A share arrived meanwhile: page 2 starts with a row page 1 already had.
    second = [first[2], _item(3), _item(4)]
    merged = merge_page(first, second, 2)
    assert [item.id for item in merged] == ["s0", "s1", "s2", "s3", "s4"]
    assert has_more(shown=5, total=9, fetched=3)
    assert not has_more(shown=9, total=9, fetched=3)
    assert not has_more(shown=5, total=9, fetched=0)  # the server has no more to give


def test_the_list_panel_pages_through_the_helpers_and_keeps_the_query():
    source = (Path(i18n.__file__).resolve().parent / "ui" / "share_list_panel.py").read_text(encoding="utf-8")
    assert "self._items = merge_page(self._items, resp.items, page)" in source
    assert "has_more(len(self._items), resp.total, len(resp.items))" in source
    # "Load more" continues the query the rows on screen answer.
    assert "self._load(self._query, page=self._page + 1)" in source
    assert "page_size=200" not in source


def test_who_may_change_a_share_is_the_servers_word_where_it_gives_one():
    from fileheron_client.ui.share_format import server_says

    assert server_says(True, fallback=False) is True
    assert server_says(False, fallback=True) is False  # a client's own upload: not theirs to extend
    assert server_says(None, fallback=True) is True  # a server before v2.41.0
    source = (Path(i18n.__file__).resolve().parent / "ui" / "share_detail_view.py").read_text(encoding="utf-8")
    assert 'self._server_says("viewer_can_change_lifetime")' in source
    assert 'self._server_says("viewer_can_end")' in source


def test_a_client_reads_how_long_the_company_keeps_the_upload():
    from fileheron_client.ui.share_format import client_kept_text

    i18n.set_locale("de", i18n.FORMAL)
    assert client_kept_text(30) == "Die Firma bewahrt Ihren Upload 30 Tage auf. Danach wird er hier gelöscht."
    assert client_kept_text(1).startswith("Die Firma bewahrt Ihren Upload 1 Tag auf.")
    assert client_kept_text(0) == "Die Firma bewahrt Ihren Upload auf, bis ihn dort jemand beendet."
    i18n.set_locale("de", i18n.INFORMAL)
    assert client_kept_text(30).startswith("Die Firma bewahrt deinen Upload 30 Tage auf.")
    source = (Path(i18n.__file__).resolve().parent / "ui" / "upload_panel.py").read_text(encoding="utf-8")
    # Only for a client, and only when the server says how long (v2.41.0).
    assert "self._client_kept_days = me.client_upload_retention_days if self._is_client else None" in source
    assert "if self._client_kept_days is not None:" in source


def test_a_refused_field_is_named_and_what_was_typed_is_never_shown():
    """FastAPI answers a badly shaped request itself, with `{"detail": [...]}`
    and no error code, so the client said only "unexpected error (HTTP 422)"
    (promotion analysis F-019). Each entry also echoes what was typed."""
    import httpx

    from fileheron_client.api.client import FIELD_ERRORS, _envelope_from_response

    body = {
        "detail": [
            {"type": "value_error", "loc": ["body", "email"], "msg": "not an email: hunter2@", "input": "hunter2@"},
            {
                "type": "string_too_short",
                "loc": ["body", "password"],
                "msg": "String should have at least 12 characters",
                "input": "hunter2",
                "ctx": {"min_length": 12},
            },
            {"type": "missing", "loc": ["body", "nickname_field"], "msg": "Field required", "input": None},
        ]
    }
    err = _envelope_from_response(httpx.Response(422, json=body))
    assert err.code == FIELD_ERRORS
    assert err.details == {
        "fields": [
            {"field": "email", "reason": "invalid"},
            {"field": "password", "reason": "too_short", "n": 12},
            {"field": "nickname_field", "reason": "missing"},
        ]
    }
    i18n.set_locale("de", i18n.FORMAL)
    text = err.localized()
    assert text == "Bitte prüfen: E-Mail ist ungültig; Passwort braucht mindestens 12 Zeichen; nickname field fehlt"
    assert "hunter2" not in text and "hunter2" not in repr(err)
    i18n.set_locale("en")
    assert err.localized().startswith("Please check: Email is not valid; Password needs at least 12 characters")
    # A 422 that names no field stays the generic sentence.
    assert _envelope_from_response(httpx.Response(422, json={"detail": "nope"})).code == "HTTP_ERROR"
