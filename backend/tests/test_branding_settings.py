"""Branding settings: logo upload/serve/delete + surfaces + link + config-public."""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import UserRole

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
_WEBP = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 64
_NOT_IMAGE = b"%PDF-1.4 not an image" + b"\x00" * 64


async def _admin_token(make_user, login_as):
    make_user(email="a@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("a@test.local", "Pass12345678!")
    return token


@pytest.mark.asyncio
async def test_get_defaults(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.get("/api/admin/settings/branding", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["logo"]["present"] is False
    assert body["show_header"] is False
    assert body["link_url"] is None


@pytest.mark.asyncio
async def test_put_surfaces_and_link_audits(make_user, db, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.put(
        "/api/admin/settings/branding",
        json={"show_header": True, "show_email": True, "link_url": "https://acme.example"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["show_header"] is True
    assert body["show_email"] is True
    assert body["link_url"] == "https://acme.example"
    rows = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.branding_changed.value).all()
    assert len(rows) >= 1


@pytest.mark.asyncio
async def test_put_rejects_bad_link(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.put(
        "/api/admin/settings/branding",
        json={"link_url": "javascript:alert(1)"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("data,ctype", [(_PNG, "image/png"), (_JPEG, "image/jpeg"), (_WEBP, "image/webp")])
async def test_upload_serve_delete(make_user, client, login_as, data, ctype):
    token = await _admin_token(make_user, login_as)
    up = await client.post(
        "/api/admin/settings/branding/logo",
        files={"file": ("logo.bin", data, "application/octet-stream")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert up.status_code == 201, up.text
    assert up.json()["logo"]["present"] is True
    assert up.json()["logo"]["content_type"] == ctype

    # Anonymous serve returns the bytes.
    served = await client.get("/api/branding/logo")
    assert served.status_code == 200
    assert served.content == data

    # config-public now advertises the logo.
    cfg = await client.get("/api/config-public")
    assert cfg.json()["branding"]["logo_url"] == "/api/branding/logo"

    # Delete clears it.
    rem = await client.delete("/api/admin/settings/branding/logo", headers={"Authorization": f"Bearer {token}"})
    assert rem.status_code == 200
    assert rem.json()["logo"]["present"] is False
    assert (await client.get("/api/branding/logo")).status_code == 404


@pytest.mark.asyncio
async def test_upload_rejects_non_image(make_user, client, login_as):
    token = await _admin_token(make_user, login_as)
    resp = await client.post(
        "/api/admin/settings/branding/logo",
        files={"file": ("x.png", _NOT_IMAGE, "image/png")},  # lies about type
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 415
    assert resp.json()["code"] == "INVALID_LOGO_TYPE"


@pytest.mark.asyncio
async def test_logo_404_when_unset(client):
    assert (await client.get("/api/branding/logo")).status_code == 404


@pytest.mark.asyncio
async def test_admin_only(make_user, client, login_as):
    make_user(email="c@test.local", role=UserRole.client, password="Pass12345678!")
    token, _ = await login_as("c@test.local", "Pass12345678!")
    r = await client.get("/api/admin/settings/branding", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_a_failed_save_does_not_leave_the_new_logo_blobs_behind(make_user, client, login_as, monkeypatch):
    """The bytes are written before the rows that point at them. A failure
    after that (here: the audit write) rolled the rows back and left both new
    blobs with nothing referencing them and no sweeper that would look (audit
    2026-11-08)."""
    from app.routers.admin.settings import branding as branding_router
    from app.services.storage_backend import get_storage_backend

    token = await _admin_token(make_user, login_as)
    backend = get_storage_backend()
    written: list[str] = []
    real_finalize = backend.finalize

    def _spy_finalize(tmp_path, locator):
        written.append(locator)
        return real_finalize(tmp_path, locator)

    monkeypatch.setattr(backend, "finalize", _spy_finalize)

    def _boom(*_a, **_k):
        raise RuntimeError("audit write failed")

    monkeypatch.setattr(branding_router, "record_audit_event", _boom)

    with pytest.raises(RuntimeError):
        await client.post(
            "/api/admin/settings/branding/logo",
            files={"file": ("logo.png", _PNG, "image/png")},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert written, "the upload never reached the storage backend"
    for loc in written:
        assert not backend.exists(loc), f"{loc} survived the rollback"


@pytest.mark.asyncio
async def test_the_logo_is_stored_and_transcoded_off_the_event_loop(make_user, client, login_as, monkeypatch):
    """B6-16: the async route stored the original (an S3 PUT there), decoded and
    resized the client PNG, and committed, all on the backend's one event loop."""
    import asyncio

    from app.services import image as image_svc
    from app.services.storage_backend import get_storage_backend

    token = await _admin_token(make_user, login_as)
    backend = get_storage_backend()
    on_loop: list[tuple[str, bool]] = []

    def _spy(name, real):
        def wrapper(*a, **kw):
            try:
                asyncio.get_running_loop()
                on_loop.append((name, True))
            except RuntimeError:
                on_loop.append((name, False))
            return real(*a, **kw)

        return wrapper

    monkeypatch.setattr(backend, "finalize", _spy("finalize", backend.finalize))
    monkeypatch.setattr(image_svc, "to_client_png", _spy("to_client_png", image_svc.to_client_png))
    resp = await client.post(
        "/api/admin/settings/branding/logo",
        files={"file": ("logo.png", _PNG, "image/png")},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 201, resp.text
    assert ("finalize", False) in on_loop and ("to_client_png", False) in on_loop, on_loop
    assert not [name for name, looped in on_loop if looped], on_loop


@pytest.mark.asyncio
async def test_the_powered_by_line_is_on_until_an_admin_turns_it_off_and_the_public_pages_are_told(
    make_user, client, login_as
):
    """The pages outsiders see carry the instance's own name at the top and one
    "powered by" line for the product at the foot (owner's decision D-014): on
    by default, the admin's to switch off, and read by the public pages from
    `/api/config-public` without signing in."""
    token = await _admin_token(make_user, login_as)
    headers = {"Authorization": f"Bearer {token}"}

    assert (await client.get("/api/admin/settings/branding", headers=headers)).json()["powered_by"] is True
    assert (await client.get("/api/config-public")).json()["branding"]["powered_by"] is True

    off = await client.put("/api/admin/settings/branding", json={"powered_by": False}, headers=headers)
    assert off.status_code == 200, off.text
    assert off.json()["powered_by"] is False
    assert (await client.get("/api/config-public")).json()["branding"]["powered_by"] is False
    # The other switches are left as they were.
    assert off.json()["show_public"] is False
