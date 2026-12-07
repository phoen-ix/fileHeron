"""Admin user management endpoints + erasure."""

from __future__ import annotations

import pytest

from app.models.api_token import ApiToken
from app.models.audit_log import AuditEventType, AuditLog
from app.models.file import File, FileState
from app.models.user import UserRole


@pytest.mark.asyncio
async def test_admin_list_users_filters(make_user, db, client, login_as):
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    make_user(email="alice@test.local", role=UserRole.client, display_name="Alice")
    make_user(email="bob@test.local", role=UserRole.employee, display_name="Bob")
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.get("/api/admin/users?q=alice", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert any(u["display_name"] == "Alice" for u in items)
    assert all("Bob" not in u["display_name"] for u in items)


@pytest.mark.asyncio
async def test_admin_list_users_bulk_hydration(make_user, db, client, login_as):
    """The list endpoint hydrates has_2fa + requires_2fa in bulk; assert the
    values are correct for a mixed page (regression for the N+1 refactor)."""
    import json
    from datetime import datetime, timezone

    from app.models.user_totp import UserTOTP
    from app.services import settings as settings_svc

    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    with_totp = make_user(email="totp@test.local", role=UserRole.client, display_name="Has2FA")
    make_user(email="no2fa@test.local", role=UserRole.employee, display_name="No2FA")
    db.add(
        UserTOTP(
            user_id=with_totp.id,
            secret_encrypted=b"dummy",
            enabled_at=datetime.now(tz=timezone.utc).replace(tzinfo=None),
            last_used_counter=0,
        )
    )
    # Require 2FA for employees → `without` (employee, no TOTP) must show requires_2fa.
    settings_svc.set_value(
        db,
        key=settings_svc.Keys.TWOFA_REQUIRED_ROLES,
        value=json.dumps(["employee"]),
        actor=None,
    )
    db.commit()
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.get("/api/admin/users?page_size=200", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    by_email = {u["email"]: u for u in resp.json()["items"]}
    assert by_email["totp@test.local"]["has_2fa"] is True
    assert by_email["totp@test.local"]["requires_2fa"] is False  # already enrolled
    assert by_email["no2fa@test.local"]["has_2fa"] is False
    assert by_email["no2fa@test.local"]["requires_2fa"] is True  # employee policy
    assert by_email["admin@test.local"]["requires_2fa"] is False  # not in policy


@pytest.mark.asyncio
async def test_admin_users_storage_is_db_authoritative(make_user, db, client, login_as):
    """The Storage column sums file bytes from the DB (excludes deleted) - it
    must not depend on the volatile Redis quota counter."""
    from datetime import datetime, timedelta, timezone

    from app.models.share import Share, ShareKind, ShareState

    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="store@test.local", role=UserRole.client, display_name="Storer")
    share = Share(
        created_by_id=target.id,
        kind=ShareKind.outbound,
        subject=None,
        message=None,
        expires_at=(datetime.now(tz=timezone.utc) + timedelta(hours=1)).replace(tzinfo=None),
        state=ShareState.active,
    )
    db.add(share)
    db.flush()
    db.add_all(
        [
            File(
                id="st-a",
                share_id=share.id,
                uploaded_by_id=target.id,
                original_filename="a",
                mime_type="application/octet-stream",
                size_bytes=2000,
                storage_path="/a",
                state=FileState.clean,
            ),
            File(
                id="st-b",
                share_id=share.id,
                uploaded_by_id=target.id,
                original_filename="b",
                mime_type="application/octet-stream",
                size_bytes=9_000_000,
                storage_path="/b",
                state=FileState.deleted,
            ),  # excluded
        ]
    )
    db.commit()
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.get("/api/admin/users?page_size=200", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    row = next(u for u in resp.json()["items"] if u["email"] == "store@test.local")
    assert row["storage_used_bytes"] == 2000

    # Single-user detail uses the same authoritative source.
    detail = await client.get(f"/api/admin/users/{target.id}", headers={"Authorization": f"Bearer {token}"})
    assert detail.json()["storage_used_bytes"] == 2000


@pytest.mark.asyncio
async def test_admin_patch_user_role_audits(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client)
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"role": "employee"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "employee"
    audits = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.role_changed.value).all()
    assert len(audits) == 1
    assert audits[0].actor_user_id == admin.id


@pytest.mark.asyncio
async def test_admin_cannot_disable_self(make_user, db, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.patch(
        f"/api/admin/users/{admin.id}",
        json={"is_disabled": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "CANNOT_DISABLE_SELF"


@pytest.mark.asyncio
async def test_force_password_reset_returns_token(make_user, db, client, login_as):
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client)
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.post(
        f"/api/admin/users/{target.id}/force-password-reset",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["plaintext_token"]) > 30


@pytest.mark.asyncio
async def test_force_password_reset_hands_the_admin_a_link_that_resets(make_user, db, client, login_as):
    """The page headed "Password reset link" showed a bare token: the admin had
    nothing to pass on unless they knew the URL scheme by heart (found by an
    e2e chain that tried to open what the admin was given, 2026-11-21). The
    link is the site's own reset page, the one the "Forgot password" mail
    carries."""
    from app.services import settings as settings_svc

    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client, password="OldPassword123!")
    settings_svc.set_value(db, key="site.url", value="https://files.example.test", actor=None)
    db.commit()
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.post(
        f"/api/admin/users/{target.id}/force-password-reset",
        headers={"Authorization": f"Bearer {token}"},
    )
    body = resp.json()
    assert body["reset_url"] == f"https://files.example.test/reset-password/{body['plaintext_token']}"

    # ...and what it carries is a working reset.
    done = await client.post(
        "/api/auth/reset-password",
        json={"token": body["reset_url"].rsplit("/", 1)[1], "new_password": "BrandNew!Pass9word"},
    )
    assert done.status_code == 200, done.text
    assert (
        await client.post("/api/auth/login", json={"email": "t@test.local", "password": "BrandNew!Pass9word"})
    ).status_code == 200


@pytest.mark.asyncio
async def test_erase_user_hard_deletes_files_and_anonymizes(make_user, db, client, login_as, tmp_path):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client)

    # Seed an uploaded file (no share needed for the erasure walk -
    # it queries by uploaded_by_id directly).
    on_disk = tmp_path / "file.bin"
    on_disk.write_bytes(b"x" * 100)
    from datetime import datetime, timedelta, timezone

    from app.models.share import Share, ShareKind, ShareState

    share = Share(
        created_by_id=admin.id,
        kind=ShareKind.outbound,
        subject=None,
        message=None,
        expires_at=(datetime.now(tz=timezone.utc) + timedelta(hours=1)).replace(tzinfo=None),
        state=ShareState.active,
    )
    db.add(share)
    db.flush()
    f = File(
        id="erasure-file",
        share_id=share.id,
        original_filename="x.bin",
        mime_type="application/octet-stream",
        size_bytes=100,
        state=FileState.ready_unscanned,
        storage_path=str(on_disk),
        uploaded_by_id=target.id,
    )
    db.add(f)
    db.commit()

    # Also seed a refresh + an api token for the target so we can prove
    # they get wiped.
    db.add(
        ApiToken(
            owner_user_id=target.id,
            name="for-erasure-test",
            prefix="abc12345",
            secret_hash="deadbeef",
            last4="abcd",
        )
    )
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.post(
        f"/api/admin/users/{target.id}/erase",
        json={"password": "Pass12345678!"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted_files"] == 1
    assert body["deleted_bytes"] == 100

    # File on disk gone, file row marked deleted, user anonymized.
    assert not on_disk.exists()
    db.expire_all()
    f_after = db.query(File).filter(File.id == f.id).one()
    assert f_after.state == FileState.deleted

    from app.models.user import User

    t_after = db.query(User).filter(User.id == target.id).one()
    assert t_after.email == f"erased-{target.id}@erased.invalid"
    assert t_after.display_name == "[erased]"
    assert t_after.password_hash == ""
    assert t_after.is_disabled is True

    # API token gone.
    assert db.query(ApiToken).filter(ApiToken.owner_user_id == target.id).count() == 0

    # Audit row present with admin as actor.
    audits = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.user_erased.value).all()
    assert len(audits) == 1
    assert audits[0].actor_user_id == admin.id


@pytest.mark.asyncio
async def test_admin_erase_self_refused(make_user, client, login_as):
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.post(
        f"/api/admin/users/{admin.id}/erase",
        json={"password": "Pass12345678!"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "CANNOT_ERASE_SELF"


@pytest.mark.asyncio
async def test_disabling_a_user_ends_their_access_tokens_too(make_user, db, client, login_as):
    """Through jwt_session.revoke_all_user_refresh_tokens, which stamps
    sessions_invalidated_at: the direct UPDATE revoked the refresh rows only,
    bypassing the one chokepoint every other revoke goes through (audit
    2026-11-08)."""
    from app.models.refresh_token import RefreshToken

    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client, password="Pass12345678!")
    await login_as("t@test.local", "Pass12345678!")
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.patch(
        f"/api/admin/users/{target.id}",
        json={"is_disabled": True},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200, resp.text
    db.expire_all()
    db.refresh(target)
    assert target.sessions_invalidated_at is not None
    live = db.query(RefreshToken).filter(RefreshToken.user_id == target.id, RefreshToken.revoked_at.is_(None))
    assert live.count() == 0


@pytest.mark.asyncio
async def test_force_reset_answers_the_records_own_expiry(make_user, db, client, login_as):
    from app.models.password_reset_token import PasswordResetToken

    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", role=UserRole.client)
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.post(
        f"/api/admin/users/{target.id}/force-password-reset",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert resp.status_code == 200, resp.text
    record = db.query(PasswordResetToken).filter(PasswordResetToken.user_id == target.id).one()
    assert resp.json()["expires_at"].startswith(record.expires_at.isoformat()[:19])


@pytest.mark.asyncio
async def test_admin_patch_refuses_a_blank_display_name(make_user, db, client, login_as):
    """`min_length=1` passes "   ", and the service saved it trimmed - an empty
    name in every picker, share page and mail. The self-service route and
    admin create both refused it."""
    make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    target = make_user(email="t@test.local", display_name="Theo")
    token, _ = await login_as("admin@test.local", "Pass12345678!")

    resp = await client.patch(
        f"/api/admin/users/{target.id}", json={"display_name": "   "}, headers={"Authorization": f"Bearer {token}"}
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "INVALID_DISPLAY_NAME"
    db.expire_all()
    assert target.display_name == "Theo"
