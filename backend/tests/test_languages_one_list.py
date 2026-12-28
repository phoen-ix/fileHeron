"""One list of languages on the server, and two forms of address.

Promotion analysis F-032: a language was written out as "en or de" by hand in a
dozen places, and most of them said nothing when a third was added. And D-003:
German addressed people as "du" in 190 texts and every mail, as "Sie" in 80.
Both forms exist now; which one a person reads is their choice, else the
instance's ("Sie" unless an admin changes it).
"""

from __future__ import annotations

import pytest

from app import languages
from app.models.user import Locale, User, UserRole
from app.schemas.legal_settings import LegalDocUpdate
from app.schemas.setup import CompleteSetupRequest
from app.services import email as email_svc
from app.services import settings as settings_svc
from app.services import site as site_svc

K = settings_svc.Keys


def test_the_list_is_what_an_accounts_language_may_be():
    assert set(languages.LANGUAGES) == {loc.value for loc in Locale}
    assert [lang.code for lang in languages.LANGUAGES.values()] == list(languages.LANGUAGES)


def test_the_places_that_still_name_languages_by_hand_name_exactly_these():
    """Where a field per language cannot be derived (a request body's shape),
    this is what finds it when a language is added."""
    assert set(LegalDocUpdate.model_fields) - {"enabled"} == set(languages.CODES)
    accepted = CompleteSetupRequest.model_fields["locale"].annotation
    assert set(getattr(accepted, "__args__", ())[0].__args__) == set(languages.CODES)


@pytest.mark.parametrize(
    ("locale", "formality", "reads", "looks_in"),
    [
        ("en", "informal", "en", ("en",)),
        ("en", "formal", "en", ("en",)),
        ("de", "formal", "de", ("de", "en")),
        ("de", "informal", "de-du", ("de-du", "de", "en")),
        ("de", None, "de", ("de", "en")),
        ("xx", "informal", "en", ("en",)),
    ],
)
def test_a_form_of_address_is_an_overlay_on_its_language(locale, formality, reads, looks_in):
    message = languages.message_locale(locale, formality)
    assert message == reads
    assert languages.chain(message) == looks_in
    assert languages.code_of(message) == (locale if locale in languages.LANGUAGES else "en")


def test_the_picker_offers_both_german_forms_and_one_english():
    assert [(p["locale"], p["formality"], p["name"]) for p in languages.picker()] == [
        ("en", None, "English"),
        ("de", "formal", "Deutsch (Sie)"),
        ("de", "informal", "Deutsch (du)"),
    ]


def test_german_dates_are_day_month_year_with_german_month_names():
    from datetime import datetime

    from app.services import email_placeholders as ep

    assert ep.format_dt_locale(datetime(2027, 1, 5, 14, 30), "de", "Europe/Vienna") == (
        "05.01.2027, 15:30:00 (Europe/Vienna)"
    )
    from babel.dates import format_date

    assert format_date(datetime(2027, 1, 5), format="long", locale=languages.babel_of("de")) == "5. Januar 2027"


def test_the_instance_says_sie_until_an_admin_says_otherwise(db):
    assert site_svc.default_formality(db) == "formal"
    assert site_svc.effective_formality(db, None) == "formal"
    assert site_svc.effective_formality(db, "informal") == "informal"
    assert site_svc.effective_formality(db, "nonsense") == "formal"

    settings_svc.set_value(db, key=K.LANGUAGE_INFORMAL_DEFAULT, value="true", actor=None)
    db.commit()
    assert site_svc.default_formality(db) == "informal"
    assert site_svc.effective_formality(db, None) == "informal"
    assert site_svc.effective_formality(db, "formal") == "formal"


async def _token(make_user, login_as, email="p@test.local", locale=Locale.de) -> tuple[User, dict]:
    user = make_user(email=email, role=UserRole.employee, password="Pass12345678!")
    user.locale = locale
    token, _ = await login_as(email, "Pass12345678!")
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_a_person_chooses_their_form_and_can_hand_the_choice_back(client, db, make_user, login_as):
    user, headers = await _token(make_user, login_as)
    db.commit()

    me = (await client.get("/api/account/me", headers=headers)).json()
    assert (me["locale"], me["formality"]) == ("de", None)
    assert (await client.get("/api/config-public")).json()["formality_default"] == "formal"

    chosen = await client.patch("/api/account/locale", json={"locale": "de", "formality": "informal"}, headers=headers)
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["formality"] == "informal"
    # Changing the language alone leaves the choice alone ...
    assert (await client.patch("/api/account/locale", json={"locale": "en"}, headers=headers)).json()[
        "formality"
    ] == "informal"
    # ... and null hands it back to the instance.
    back = await client.patch("/api/account/locale", json={"locale": "de", "formality": None}, headers=headers)
    assert back.json()["formality"] is None
    refused = await client.patch("/api/account/locale", json={"locale": "de", "formality": "rude"}, headers=headers)
    assert refused.status_code == 422


def test_a_mail_takes_its_recipients_form_and_a_stranger_the_instances(db, make_user):
    """The reader's own choice wins; whoever made none - and whoever has no
    account at all - is addressed as the instance says."""
    chose_sie = make_user(email="sie@test.local", role=UserRole.client)
    chose_sie.locale, chose_sie.formality = Locale.de, "formal"
    chose_du = make_user(email="du@test.local", role=UserRole.client)
    chose_du.locale, chose_du.formality = Locale.de, "informal"
    chose_nothing = make_user(email="default@test.local", role=UserRole.client)
    chose_nothing.locale = Locale.de
    db.commit()
    ctx = {"display_name": "Ada", "reset_url": "https://x.test/reset/abc"}

    def reads(**who) -> str:
        subject, text, html = email_svc.render_email("de", "reset_password", ctx, db=db, **who)
        assert html is not None
        informal = "öffne diesen Link" in text and "Hallo Ada" in text and "dein" in html
        formal = "öffnen Sie diesen Link" in text and "Guten Tag Ada" in text and "Ihr" in html
        assert informal != formal, text
        return "du" if informal else "Sie"

    stranger = {"recipient_email": "stranger@elsewhere.example"}
    assert reads(recipient_user_id=chose_sie.id) == "Sie"
    assert reads(recipient_user_id=chose_du.id) == "du"
    assert reads(recipient_user_id=chose_nothing.id) == "Sie"
    assert reads(**stranger) == "Sie"

    settings_svc.set_value(db, key=K.LANGUAGE_INFORMAL_DEFAULT, value="true", actor=None)
    db.commit()
    assert reads(recipient_user_id=chose_sie.id) == "Sie"
    assert reads(recipient_user_id=chose_nothing.id) == "du"
    assert reads(**stranger) == "du"
    # English has one form, whatever anyone chose.
    assert "Hi Ada" in email_svc.render_email("en", "reset_password", ctx, db=db, recipient_user_id=chose_du.id)[1]


def test_a_subject_takes_the_form_too(db, make_user):
    ctx = {"sender_name": "Sarah Baumgartner", "app_name": "Muster GmbH"}
    assert email_svc.resolve_subject("de", "share_created", ctx, "Muster GmbH") == (
        "Muster GmbH: Sarah Baumgartner hat Ihnen Dateien gesendet"
    )
    assert email_svc.resolve_subject("de-du", "share_created", ctx, "Muster GmbH") == (
        "Muster GmbH: Sarah Baumgartner hat dir Dateien gesendet"
    )
    # A subject that addresses nobody exists once and serves both.
    assert email_svc.resolve_subject("de-du", "verify", {}, "x") == email_svc.resolve_subject("de", "verify", {}, "x")


def test_the_informal_overlay_holds_only_what_differs_and_nothing_of_its_own():
    """A file in `de-du/` that is identical to `de/`, or that `de/` does not
    have, is a copy that will drift or a mail nobody formal can get."""
    import json

    root = email_svc._TEMPLATE_ROOT
    with_overlay = [lang for lang in languages.LANGUAGES.values() if lang.informal]
    assert with_overlay, "no language has an informal form any more - nothing was checked"
    for lang in with_overlay:
        overlay, full = root / lang.informal, root / lang.code
        assert any(overlay.glob("*.j2")), f"{lang.informal}/ holds no mail"
        for path in sorted(overlay.glob("*.j2")):
            twin = full / path.name
            assert twin.is_file(), f"{path.name} exists only in the informal overlay"
            assert path.read_text("utf-8") != twin.read_text("utf-8"), f"{path.name} is the same in both forms"
        informal = json.loads((overlay / "subjects.json").read_text("utf-8"))
        formal = json.loads((full / "subjects.json").read_text("utf-8"))
        assert set(informal) <= set(formal)
        assert not [k for k, v in informal.items() if formal[k] == v]


@pytest.mark.parametrize("form", ["de", "de-du"])
def test_neither_german_form_borrows_the_others_pronouns(form):
    """The formal mails say "Sie" and never "du"; the informal ones the reverse
    (apart from "Sie liegen", where "sie" are the files)."""
    import re

    root = email_svc._TEMPLATE_ROOT
    informal_words = re.compile(r"\b(du|dich|dir|dein|deine[mnrs]?|Du|Dich|Dir|Dein|Deine[mnrs]?)\b")
    formal_words = re.compile(r"\b(Ihnen|Ihr|Ihre[mnrs]?)\b|\bSie (haben|können|waren|brauchen|sich|müssen|möchten)\b")
    wrong = informal_words if form == "de" else formal_words
    found = [
        f"{path.name}: {line.strip()[:80]}"
        for path in sorted((root / form).glob("*.j2"))
        for line in path.read_text("utf-8").splitlines()
        if wrong.search(line)
    ]
    assert found == []
