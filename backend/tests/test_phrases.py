"""Texts the server words itself are worded per reader (`services/phrases.py`).

Some of what a mail shows was put together in code as English and handed to the
template as it was - a browser's name, "unknown", "3 files (ZIP)", an update's
outcome - so German mails carried English fragments (promotion analysis F-011,
F-038) and an alert's subject was its internal code (F-007).
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from app import languages
from app.services import admin_alerts, cron_schedule, email_placeholders, phrases
from app.services import email as email_svc
from app.services.login_alert import _ua_phrase

_APP = Path(__file__).resolve().parents[1] / "app"
_BOOKS = _APP / "templates" / "email"


def _book(place: str) -> dict:
    return json.loads((_BOOKS / place / "phrases.json").read_text(encoding="utf-8"))


def _fields(entry) -> set[str]:
    texts = entry.values() if isinstance(entry, dict) else [entry]
    return {name for text in texts for name in re.findall(r"\{(\w+)\}", text)}


def test_every_complete_language_has_every_phrase_with_the_same_values():
    english = _book("en")
    for lang in languages.LANGUAGES.values():
        if lang.code == languages.BASE or not lang.complete:
            continue
        book = _book(lang.code)
        assert set(book) == set(english), lang.code
        for key, entry in english.items():
            assert _fields(book[key]) == _fields(entry), f"{lang.code}: {key}"
            assert isinstance(book[key], dict) == isinstance(entry, dict), f"{lang.code}: {key}"


def test_every_phrase_the_code_names_exists():
    """A key no language has prints as the key itself; this reads every literal
    key handed to `phrases.say` / `recipe` / `text` in the app."""
    english = _book("en")
    named: set[str] = set()
    for path in _APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in ("say", "recipe", "text") or getattr(node.func.value, "id", "") != "phrases":
                continue
            position = {"say": 2, "recipe": 0, "text": 1}[node.func.attr]
            if len(node.args) > position and isinstance(node.args[position], ast.Constant):
                named.add(node.args[position].value)
    assert len(named) >= 10
    assert named <= set(english), named - set(english)


def test_every_ops_reason_has_its_sentence_and_names_only_values_the_mail_hands_over():
    english = _book("en")
    for reason in admin_alerts.OPS_REASONS:
        assert f"ops.{reason}" in english, reason
        assert _fields(english[f"ops.{reason}"]) <= set(admin_alerts.HEADLINE_VALUES), reason


def test_every_scheduled_task_has_a_name_and_a_sentence():
    """The registry holds no wording of its own: a task without its two phrases
    would show the phrase's key on the Scheduled tasks page."""
    english = _book("en")
    for name in cron_schedule.REGISTRY:
        assert f"task.{name}.title" in english and f"task.{name}.help" in english, name
    tasks = {key.split(".")[1] for key in english if key.startswith("task.") and key != "task.named"}
    assert tasks == set(cron_schedule.REGISTRY), "a phrase for a task that no longer exists"


def test_every_mail_placeholder_has_a_name_and_a_sentence():
    """A placeholder holds no wording of its own either: the Email templates
    page listed each token's name and help as the English literals the registry
    carried, on a German page too."""
    english = _book("en")
    keys = {p.key for spec in email_placeholders.REGISTRY.values() for p in spec.placeholders}
    assert len(keys) >= 60
    for key in keys:
        assert f"placeholder.{key}.label" in english and f"placeholder.{key}.help" in english, key
    worded = {key.split(".")[1] for key in english if key.startswith("placeholder.")}
    assert worded == keys, "a phrase for a placeholder that no longer exists"


def test_the_placeholder_list_is_worded_for_the_admin_who_reads_it():
    def row(code: str) -> dict:
        return next(
            p for p in email_placeholders.placeholders_for_ui("share_created", code) if p["token"] == "[SENDER]"
        )

    assert (row("en")["label"], row("en")["description"]) == (
        "Sender name",
        "Display name of the person who sent the share.",
    )
    assert (row("de")["label"], row("de")["description"]) == (
        "Name des Absenders",
        "Anzeigename der Person, die die Freigabe gesendet hat.",
    )
    assert row("de-du") == row("de")
    assert email_placeholders.placeholders_for_ui("share_created") == email_placeholders.placeholders_for_ui(
        "share_created", "en"
    )


def test_every_hint_the_mail_tests_answer_with_exists_and_none_is_left_over():
    """The SMTP and IMAP test routes pick a hint by its key and word it at the
    end, so the key is a plain string in the code - read them all."""
    english = _book("en")
    named: set[str] = set()
    for path in _APP.rglob("*.py"):
        named |= set(re.findall(r'"(hint\.[a-z_.]+)"', path.read_text(encoding="utf-8")))
    assert len(named) >= 9
    assert named == {key for key in english if key.startswith("hint.")}


_FORMAL = re.compile(r"\b(Ihnen|Ihr|Ihre[mnrs]?)\b|\bSie\b")
_INFORMAL = re.compile(r"\b(du|dich|dir|dein|deine[mnrs]?|Du|Dich|Dir|Dein|Deine[mnrs]?)\b")


def _wordings(entry) -> list[str]:
    return list(entry.values()) if isinstance(entry, dict) else [entry]


def test_an_informal_phrase_book_holds_only_what_differs_and_each_form_its_own_pronouns():
    """The mails' check for this reads the templates; a phrase is worded in
    the same two forms and had no check at all."""
    with_overlay = [lang for lang in languages.LANGUAGES.values() if lang.informal]
    assert with_overlay, "no language has an informal form any more - nothing was checked"
    for lang in with_overlay:
        formal, informal = _book(lang.code), _book(lang.informal)
        assert informal, f"{lang.informal}/phrases.json is empty"
        assert set(informal) <= set(formal), "a phrase only the informal form has"
        assert not [key for key, entry in informal.items() if formal[key] == entry], "the same in both forms"
        for key, entry in formal.items():
            for wording in _wordings(entry):
                assert not _INFORMAL.search(wording), f"{lang.code}: {key} says du"
                if _FORMAL.search(wording):
                    assert key in informal, f"{key} addresses the reader as Sie and has no informal wording"
        for key, entry in informal.items():
            for wording in _wordings(entry):
                assert not _FORMAL.search(wording), f"{lang.informal}: {key} says Sie"


def test_an_alert_about_a_task_names_it_by_what_it_does():
    subject, text, _html = email_svc.render_email(
        "de", "ops_alert", {"reason": "cron_failed", "job_name": "expire_files"}
    )
    assert subject.endswith(": Die geplante Aufgabe „Abgelaufene Freigaben beenden (expire_files)“ ist fehlgeschlagen")
    assert "Abgelaufene Freigaben beenden (expire_files)" in text


def test_a_phrase_is_worded_in_the_readers_language_and_falls_back_to_english():
    assert phrases.text("en", "unknown") == "unknown"
    assert phrases.text("de", "unknown") == "unbekannt"
    # The informal overlay has no book of its own: it reads the language's.
    assert phrases.text("de-du", "unknown") == "unbekannt"
    assert phrases.text("de", "no.such.phrase") == "no.such.phrase"


def test_a_phrase_that_counts_picks_its_form():
    assert phrases.text("en", "files_zip", n=1) == "1 file (ZIP)"
    assert phrases.text("de", "files_zip", n=1) == "1 Datei (ZIP)"
    assert phrases.text("de", "files_zip", n=3) == "3 Dateien (ZIP)"


def test_a_value_may_be_a_phrase_a_list_or_a_moment():
    what = phrases.recipe("ops.detail.update_what.auto")
    assert phrases.text("de", "ops.detail.update_done", what=what, tag="v9.9.9") == (
        "Das automatische Update auf v9.9.9 ist abgeschlossen; die neue Version läuft."
    )
    items = [phrases.recipe("ops.detail.cron_failing", name=name, n=3, hours=3) for name in ("a", "b")]
    assert phrases.text("en", "ops.detail.list", items=items) == (
        "a failed 3 times in the last 3 hours; b failed 3 times in the last 3 hours"
    )
    deadline = phrases.moment("2027-01-05T14:30:00")
    worded = phrases.text("de", "ops.detail.auto_scheduled", tz="Europe/Vienna", tag="v9.9.9", deadline=deadline)
    assert "spätestens 05.01.2027, 15:30:00 (Europe/Vienna)." in worded


def test_say_keeps_the_english_wording_and_the_recipe():
    payload = phrases.say({"reason": "x"}, "detail", "ops.detail.rollback_done", tag="v1.2.3")
    assert payload["detail"] == "The rollback to v1.2.3 finished; that version is running."
    assert payload[phrases.RECIPES] == {"detail": {"key": "ops.detail.rollback_done", "args": {"tag": "v1.2.3"}}}
    # JSON all the way: the payload is stored in a row and travels the queue.
    assert json.loads(json.dumps(payload)) == payload
    german = phrases.localize(payload, "de")
    assert german["detail"] == "Das Zurücksetzen auf v1.2.3 ist abgeschlossen; diese Version läuft."
    assert payload["detail"].startswith("The rollback")  # the original is untouched


@pytest.mark.parametrize(
    "ua, english, german",
    [
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/135.0.0.0 Safari/537.36",
            "Chrome 135 on Windows",
            "Chrome 135 unter Windows",
        ),
        ("curl/8.5.0", "a browser on unknown system", "ein Browser unter unbekanntem System"),
        ("", "unknown browser", "unbekannter Browser"),
    ],
)
def test_a_browser_is_named_in_the_readers_language(ua, english, german):
    key, values = _ua_phrase(ua)
    assert phrases.text("en", key, **values) == english
    assert phrases.text("de", key, **values) == german


def test_a_german_sign_in_alert_carries_no_english_fragment():
    payload = {"display_name": "Bea", "via": "password", "ip_address": None, "at": "2027-01-05T14:30:00"}
    key, values = _ua_phrase("Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0")
    phrases.say(payload, "ua_summary", key, **values)
    phrases.say(payload, "ip_address", "unknown")
    _subject, text, html = email_svc.render_email("de", "login_alert", payload)
    assert "Firefox 128 unter Linux" in text and "Firefox 128 unter Linux" in html
    assert "unbekannt" in text
    assert " on Linux" not in text and "unknown" not in text and "unknown" not in (html or "")


@pytest.mark.parametrize("slug", ["password_changed", "totp_enabled", "lockout_warning"])
def test_a_security_mail_shows_the_address_or_says_unknown_in_german(slug):
    """These three showed "~3fa2c", a fingerprint of the network nobody can
    read (F-013), or the English word for a missing address (F-011)."""
    base = {"display_name": "Bea", "reset_url": "https://x.test/forgot-password", "locked_until": "2027-01-05T14:30:00"}
    _s, text, html = email_svc.render_email(
        "de", slug, email_svc.or_unknown({**base, "ip_hint": "203.0.113.7"}, "ip_hint")
    )
    assert "203.0.113.7" in text and "203.0.113.7" in html
    _s, text, html = email_svc.render_email("de", slug, email_svc.or_unknown({**base, "ip_hint": None}, "ip_hint"))
    assert "unbekannt" in text and "unbekannt" in html
    assert "unknown" not in text and "unknown" not in html
    assert "~" not in text


def test_the_erasure_receipt_is_written_in_the_admins_language(monkeypatch):
    from types import SimpleNamespace

    from app.services import erasure
    from app.utils.timeutil import utc_now

    drawn: list[str] = []
    import reportlab.platypus as platypus

    real = platypus.Paragraph

    def recording(text, style, *args, **kwargs):
        drawn.append(text)
        return real(text, style, *args, **kwargs)

    monkeypatch.setattr(platypus, "Paragraph", recording)
    event = SimpleNamespace(
        id=7, target_id="42", actor_user_id=1, created_at=utc_now(), request_id=None, extra={"deleted_files": 3}
    )
    pdf = erasure.generate_receipt_pdf(event, locale="de", app_name="Muster & Söhne")
    assert pdf.startswith(b"%PDF")
    assert drawn[0] == "Muster &amp; Söhne - Bestätigung der Löschung personenbezogener Daten"
    assert "unwiderruflich" in drawn[1] and "Muster &amp; Söhne-Instanz" in drawn[1]
    drawn.clear()
    erasure.generate_receipt_pdf(event)
    assert drawn[0].endswith("right-to-erasure receipt")
