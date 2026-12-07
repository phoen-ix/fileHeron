"""Values stored in a MariaDB TEXT column are capped in BYTES at the boundary
(audit B8-05).

TEXT holds 65,535 bytes and strict mode refuses a longer value at flush
(error 1406), but the caps were 50,000 CHARACTERS: 40,000 characters of Greek
or Cyrillic, or a page with a few thousand emoji, passed validation and the
save answered 500 instead of a 422 naming the field. A legal page is checked
as it will be stored, after the sanitiser - which adds a `rel` to every link.
The maintenance banner had no cap at all (the SPA's is 280).

SQLite stores any length, so these assert the refusal, not the DataError.
"""

from __future__ import annotations

import pytest

from app.models.app_setting import TEXT_MAX_BYTES
from app.models.user import UserRole
from app.services import richtext

_PASSWORD = "Pass12345678!"
_GREEK = "λ" * 40_000  # 40,000 characters, 80,000 bytes


async def _admin_headers(make_user, login_as) -> dict:
    make_user(email="a@test.local", role=UserRole.admin, password=_PASSWORD)
    token, _ = await login_as("a@test.local", _PASSWORD)
    return {"Authorization": f"Bearer {token}"}


def _legal(en: str) -> dict:
    return {"imprint": {"enabled": True, "en": en, "de": ""}, "privacy": {"enabled": False, "en": "", "de": ""}}


@pytest.mark.asyncio
async def test_a_legal_page_too_big_for_its_column_is_a_422(make_user, client, login_as):
    headers = await _admin_headers(make_user, login_as)

    resp = await client.put("/api/admin/settings/legal", json=_legal(_GREEK), headers=headers)

    assert resp.status_code == 422, resp.text
    assert "imprint" in resp.text


@pytest.mark.asyncio
async def test_a_legal_page_is_measured_after_the_sanitiser_grows_it(make_user, client, login_as):
    links = '<a href="https://x.test">x</a>' * 1_500
    assert len(links) <= 50_000 and len(links.encode()) <= TEXT_MAX_BYTES < len(richtext.sanitize_html(links).encode())
    headers = await _admin_headers(make_user, login_as)

    resp = await client.put("/api/admin/settings/legal", json=_legal(links), headers=headers)

    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_a_legal_page_that_fits_is_saved(make_user, client, login_as):
    headers = await _admin_headers(make_user, login_as)
    resp = await client.put("/api/admin/settings/legal", json=_legal("<p>" + "λ" * 30_000 + "</p>"), headers=headers)
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_an_email_template_too_big_for_its_column_is_a_422(make_user, client, login_as):
    headers = await _admin_headers(make_user, login_as)
    url = "/api/admin/settings/email-templates/share_created/en"

    too_big = await client.put(url, json={"body_html": f"<p>{_GREEK}</p>"}, headers=headers)
    fits = await client.put(url, json={"body_html": "<p>" + "λ" * 30_000 + "</p>"}, headers=headers)

    assert too_big.status_code == 422, too_big.text
    assert fits.status_code == 200, fits.text


@pytest.mark.asyncio
async def test_the_maintenance_message_has_the_spas_cap(make_user, client, login_as):
    headers = await _admin_headers(make_user, login_as)
    url = "/api/admin/settings/maintenance"

    too_long = await client.put(url, json={"enabled": False, "message": "x" * 281}, headers=headers)
    fits = await client.put(url, json={"enabled": False, "message": "x" * 280}, headers=headers)

    assert too_long.status_code == 422, too_long.text
    assert fits.status_code == 200, fits.text


def test_the_maintenance_cap_is_the_spas():
    import re
    from pathlib import Path

    from app.schemas.maintenance import MESSAGE_MAX

    vue = Path(__file__).resolve().parents[2] / "frontend" / "src" / "views" / "AdminSettingsMaintenance.vue"
    assert re.findall(r'maxlength="(\d+)"', vue.read_text(encoding="utf-8")) == [str(MESSAGE_MAX)]
