"""What the setup wizard asks beside the first admin's account.

A fresh install called itself "fileHeron" in every mail to the company's
clients, showed every time in UTC, and shipped Secrets, recipients without an
account, share approval and passkey sign-in switched off with nothing saying
they exist (promotion analysis, D-013 and F-004). The wizard now takes a company
name, a time zone and the features to start with, and writes them as the new
admin.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.schemas.setup import SETUP_FEATURES, SetupFeature
from app.services import external_recipients, secret, setup, share_approval, site, webauthn
from app.services import settings as settings_svc

ACCOUNT = {"email": "chefin@muster-gmbh.example", "password": "Apfelbaum-Laterne-2027", "display_name": "Chefin"}

_ENABLED = {
    "secrets": secret.is_enabled,
    "external_recipients": external_recipients.is_enabled,
    "share_approval": share_approval.is_enabled,
    "passkey_signin": webauthn.passkey_signin_enabled,
}


def _settings_audit(db) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.settings_changed.value).all()


@pytest.mark.asyncio
async def test_the_wizard_names_the_install_and_sets_its_time_zone(client, db):
    r = await client.post(
        "/api/setup/admin", json={**ACCOUNT, "company_name": "  Muster GmbH ", "timezone": "Europe/Vienna"}
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert site.get_app_name(db) == "Muster GmbH"
    assert site.get_site_timezone(db) == "Europe/Vienna"
    (row,) = _settings_audit(db)
    assert row.actor_user_id == r.json()["user_id"] and row.target_type == "settings"
    assert row.extra == {"keys": sorted([settings_svc.Keys.APP_NAME, settings_svc.Keys.SITE_TIMEZONE])}
    assert "Muster" not in str(row.extra), "a settings audit names keys, never values"


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", [[], ["secrets"], ["share_approval", "passkey_signin"], list(SETUP_FEATURES)])
async def test_only_the_chosen_features_start_switched_on(client, db, chosen):
    r = await client.post("/api/setup/admin", json={**ACCOUNT, "features": chosen})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert {name for name, enabled in _ENABLED.items() if enabled(db)} == set(chosen)
    assert len(_settings_audit(db)) == (1 if chosen else 0)


@pytest.mark.asyncio
async def test_a_wizard_that_asks_nothing_more_changes_nothing_more(client, db):
    """An older page, or every field left empty."""
    r = await client.post("/api/setup/admin", json={**ACCOUNT, "company_name": "   ", "timezone": ""})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert settings_svc.get(db, settings_svc.Keys.APP_NAME) is None
    assert settings_svc.get(db, settings_svc.Keys.SITE_TIMEZONE) is None
    assert _settings_audit(db) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [{"timezone": "Mars/Olympus"}, {"features": ["encryption"]}, {"features": "secrets"}, {"company_name": "x" * 121}],
)
async def test_a_choice_the_server_does_not_know_creates_no_admin(client, db, extra):
    from app.models.user import User

    r = await client.post("/api/setup/admin", json={**ACCOUNT, **extra})
    assert r.status_code == 422, r.text
    assert db.query(User).count() == 0
    assert (await client.get("/api/setup/status")).json()["required"] is True


def test_every_offered_feature_has_its_switch_and_its_reader():
    assert set(setup.FEATURE_SWITCHES) == set(SETUP_FEATURES) == set(get_args(SetupFeature)) == set(_ENABLED)
    assert len(set(setup.FEATURE_SWITCHES.values())) == len(SETUP_FEATURES)


def test_the_wizard_page_offers_exactly_these_features_and_explains_each():
    """The page's list and both languages' explanations, read from the files."""
    import json

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "src"
    ts = (frontend / "api" / "setup.ts").read_text(encoding="utf-8")
    listed = re.search(r"SETUP_FEATURES: readonly SetupFeature\[\] = \[(.*?)\];", ts, re.S)
    assert listed, "frontend/src/api/setup.ts no longer lists the wizard's features"
    assert re.findall(r"'(\w+)'", listed.group(1)) == list(SETUP_FEATURES)
    for locale in ("en", "de"):
        texts = json.loads((frontend / "i18n" / "locales" / f"{locale}.json").read_text(encoding="utf-8"))["setup"]
        assert set(texts["feature"]) == set(SETUP_FEATURES), locale
        for name, text in texts["feature"].items():
            assert text["label"].strip() and len(text["help"]) > 60, (locale, name)
