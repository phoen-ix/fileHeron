"""The first mails a client receives say which company is writing and what this
is.

With the company's name set (the setup wizard asks for it, as the app name), an
invitation read "You have been invited to fileHeron" and a file notice was
signed "- fileHeron": the recipient had the sender's name, a product name they
had never heard, and no word on why a stranger's site wanted a password
(promotion analysis, F-018). Subject, opening and sign-off carry the name now,
worded so they also read right for an install that kept the product's name.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from app.services import email as email_svc
from app.services import settings as settings_svc

COMPANY = "Muster GmbH"
URL = "https://dateien.muster-gmbh.example"


def _render(db, locale: str, slug: str, ctx: dict) -> tuple[str, str, str]:
    return email_svc.render_email(
        locale, slug, ctx, app_url=URL, site_timezone="UTC", db=db, recipient_email="kundin@example.org", category=slug
    )


@pytest.fixture
def named(db):
    settings_svc.set_value(db, key=settings_svc.Keys.APP_NAME, value=COMPANY, actor=None)
    db.commit()
    return db


INVITE = {
    "display_name_hint": "Frau Kundin",
    "inviter_display_name": "Sarah Baumgartner",
    "register_url": f"{URL}/register/SAMPLETOKEN",
    "expires_at": datetime(2027, 1, 9, 14, 30),
}
SHARE = {
    "recipient_name": "Frau Kundin",
    "sender_name": "Sarah Baumgartner",
    "file_count": 1,
    "subject": "",
    "message": "",
    "expires_at": None,
    "share_url": f"{URL}/shares/abc",
    "link_url": f"{URL}/d/SAMPLETOKEN",
    "has_password": False,
}


@pytest.mark.parametrize(
    ("locale", "slug", "ctx", "subject", "opening"),
    [
        ("de", "invite", INVITE, f"{COMPANY}: Einladung zum Dateiaustausch", f"Dateiaustausch bei {COMPANY}"),
        ("en", "invite", INVITE, f"{COMPANY}: invitation to exchange files", f"file exchange at {COMPANY}"),
        (
            "de",
            "share_link_external",
            SHARE,
            f"{COMPANY}: Sarah Baumgartner hat Ihnen Dateien gesendet",
            f"Dateiaustausch-Seite von {COMPANY}",
        ),
        (
            "en",
            "share_link_external",
            SHARE,
            f"{COMPANY}: Sarah Baumgartner sent you files",
            f"file exchange site of {COMPANY}",
        ),
        ("de", "share_created", SHARE, f"{COMPANY}: Sarah Baumgartner hat Ihnen Dateien gesendet", None),
        ("en", "share_created", SHARE, f"{COMPANY}: Sarah Baumgartner sent you files", None),
    ],
)
def test_subject_opening_and_sign_off_carry_the_company(named, locale, slug, ctx, subject, opening):
    got_subject, text, html = _render(named, locale, slug, ctx)
    assert got_subject == subject
    assert text.rstrip().endswith(f"- {COMPANY}"), text
    if opening:
        assert opening in text
        assert COMPANY in html
    assert "fileHeron" not in text and "fileHeron" not in got_subject


@pytest.mark.parametrize("locale", ["de", "en"])
def test_the_invitation_says_what_this_is(named, locale):
    """A stranger is asked to set a password on a site they do not know."""
    _, text, html = _render(named, locale, "invite", INVITE)
    said = "statt sie als E-Mail-Anhang" if locale == "de" else "instead of attaching them to mails"
    assert said in text and said in html


@pytest.mark.parametrize(
    ("locale", "one", "many"), [("de", "Sie liegt auf", "Sie liegen auf"), ("en", "It is on", "They are on")]
)
def test_one_file_and_several_read_right(named, locale, one, many):
    _, single, _ = _render(named, locale, "share_link_external", SHARE)
    _, several, _ = _render(named, locale, "share_link_external", {**SHARE, "file_count": 3})
    assert one in single and many not in single
    assert many in several


@pytest.mark.parametrize("locale", ["de", "en"])
def test_an_install_that_kept_the_products_name_still_reads_right(db, locale):
    subject, text, _ = _render(db, locale, "invite", INVITE)
    assert subject.startswith("fileHeron: ")
    assert ("bei fileHeron" in text) if locale == "de" else ("at fileHeron" in text)


@pytest.mark.parametrize("slug", ["reset_password", "verify", "password_changed", "lockout_warning"])
def test_an_account_mail_is_signed_with_the_name_the_admin_set(named, slug):
    """Rendered the way the senders in services/email.py render them: with no
    app name passed. They were signed with the built-in product name whatever
    the admin had set."""
    from app.services import email_placeholders as ep

    _, text, _ = _render(named, "de", slug, ep.sample_ctx(slug, app_url=URL))
    assert f"- {COMPANY}" in text, text
    assert "fileHeron" not in text
