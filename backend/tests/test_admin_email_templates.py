"""Admin email-template editor endpoints (v1.25.0)."""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.email_template_override import EmailTemplateOverride
from app.models.user import UserRole

PW = "Pass12345678!"
_BASE = "/api/admin/settings/email-templates"


async def _admin_token(make_user, login_as):
    make_user(email="admin@test.local", role=UserRole.admin, password=PW)
    token, _ = await login_as("admin@test.local", PW)
    return token


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_list_returns_all_slugs_and_locales(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.get(_BASE, headers=_h(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert {loc["code"] for loc in body["locales"]} == {"en", "de"}
    # Every template in the registry, and nothing else. This was a hand-written
    # count (29), which failed the day two templates were added without telling
    # anyone whether the LIST was wrong or the number; the registry is the
    # source both sides read. The secret templates (v2.24.0) are their own group.
    from app.services import email_placeholders

    assert {i["slug"] for i in body["items"]} == set(email_placeholders.REGISTRY)
    assert len(body["items"]) == len(email_placeholders.REGISTRY) >= 31
    assert "secrets" in body["groups"]
    assert {i["slug"] for i in body["items"] if i["group"] == "secrets"} == {
        "secret_received",
        "secret_link_external",
        "secret_viewed",
        "secret_ended",
        "secret_requested",
        "secret_request_external",
        "secret_request_update",
    }
    item = next(i for i in body["items"] if i["slug"] == "share_created")
    assert item["has_override"] == {"en": False, "de": False}
    assert any(p["token"] == "[SHARE_LINK]" for p in body["placeholders"]["share_created"])


@pytest.mark.asyncio
async def test_the_placeholder_list_and_the_test_answer_are_in_the_admins_language(
    make_user, db, client, login_as, monkeypatch
):
    """Each token's name and help, and the sentence a test send answers with
    when no mail server is set, came from the server in English."""
    from app.models.user import Locale

    monkeypatch.setattr("app.config.settings.SMTP_HOST", "")
    admin = make_user(email="admin@test.local", role=UserRole.admin, password=PW)
    admin.locale = Locale("de")
    db.commit()
    token, _ = await login_as("admin@test.local", PW)

    listed = (await client.get(_BASE, headers=_h(token))).json()["placeholders"]["share_created"]
    one = (await client.get(f"{_BASE}/share_created/en", headers=_h(token))).json()["placeholders"]
    assert listed == one, "the list and a single template word the same tokens the same way"
    link = next(p for p in listed if p["token"] == "[SHARE_LINK]")
    assert (link["label"], link["description"]) == ("Link zur Freigabe", "Adresse, die die Freigabe öffnet.")

    sent = await client.post(
        f"{_BASE}/share_created/de/test-send", json={"body_html": "<p>[SHARE_LINK]</p>"}, headers=_h(token)
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["ok"] is False and sent.json()["error_class"] == "NotConfigured"
    assert sent.json()["error_message"].startswith("Es ist kein Mailserver eingetragen.")


@pytest.mark.asyncio
async def test_put_persists_and_audits(make_user, db, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.put(
        f"{_BASE}/share_created/de",
        json={"subject": "Neu von [SENDER]", "body_html": "<p>Hallo [RECIPIENT]!</p>"},
        headers=_h(token),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["has_override"] is True
    row = db.query(EmailTemplateOverride).filter_by(slug="share_created", locale="de").one()
    assert row.body_html == "<p>Hallo [RECIPIENT]!</p>"
    audit = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.email_template_changed).one()
    assert audit.target_id == "share_created:de"
    # Body is never recorded in the audit metadata.
    assert "Hallo" not in str(audit.extra)
    assert audit.extra == {"slug": "share_created", "locale": "de"}


@pytest.mark.asyncio
async def test_put_rejects_unknown_placeholder(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.put(
        f"{_BASE}/share_created/en",
        json={"body_html": "<p>Hi [BOGUS_TOKEN]</p>"},
        headers=_h(token),
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "UNKNOWN_PLACEHOLDER"


@pytest.mark.asyncio
async def test_put_requires_auth_link_for_reset_password(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    # Missing [RESET_LINK] → rejected.
    bad = await client.put(
        f"{_BASE}/reset_password/en",
        json={"body_html": "<p>Hi [RECIPIENT], you asked for a reset.</p>"},
        headers=_h(token),
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "MISSING_REQUIRED_PLACEHOLDER"
    # Present → accepted.
    ok = await client.put(
        f"{_BASE}/reset_password/en",
        json={"body_html": "<p>Hi [RECIPIENT], reset: [RESET_LINK]</p>"},
        headers=_h(token),
    )
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_delete_resets_to_default(make_user, db, client, login_as):
    token = await _admin_token(make_user, login_as)
    await client.put(
        f"{_BASE}/share_approved/en",
        json={"body_html": "<p>Custom [RECIPIENT]</p>"},
        headers=_h(token),
    )
    resp = await client.delete(f"{_BASE}/share_approved/en", headers=_h(token))
    assert resp.status_code == 200, resp.text
    assert resp.json()["has_override"] is False
    assert db.query(EmailTemplateOverride).filter_by(slug="share_approved", locale="en").count() == 0
    assert db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.email_template_reset).count() == 1


@pytest.mark.asyncio
async def test_preview_renders_sample_data(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.post(
        f"{_BASE}/reset_password/en/preview",
        json={"subject": "Reset for [RECIPIENT]", "body_html": '<p>Reset: <a href="[RESET_LINK]">reset</a></p>'},
        headers=_h(token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "Grace" in body["subject"]
    # Sample auth link uses the canonical path (so masking is exercised too).
    assert "/reset-password/SAMPLETOKEN" in body["html"]
    assert "Heron" in body["html"]


@pytest.mark.asyncio
async def test_unknown_template_and_locale_404(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    assert (await client.get(f"{_BASE}/nope/en", headers=_h(token))).status_code == 404
    assert (await client.get(f"{_BASE}/share_created/fr", headers=_h(token))).status_code == 404


@pytest.mark.asyncio
async def test_non_admin_forbidden(make_user, client, login_as):
    make_user(email="emp@test.local", role=UserRole.employee, password=PW)
    token, _ = await login_as("emp@test.local", PW)
    assert (await client.get(_BASE, headers=_h(token))).status_code in (401, 403)
