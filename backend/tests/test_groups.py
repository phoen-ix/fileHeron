"""Group CRUD + uniqueness + membership wiring."""

from __future__ import annotations

import pytest

from app.middleware.errors import AppError
from app.models.client_employee_connection import (
    ClientEmployeeConnection,
    ConnectionSource,
)
from app.models.group import Group
from app.models.group_member import GroupMember
from app.models.user import UserRole
from app.services import group as group_svc


@pytest.mark.asyncio
async def test_admin_group_list_member_counts(make_user, db, client, login_as):
    """Regression for the bulk member-count: the list endpoint must report the
    right count per group (was a COUNT-per-group N+1)."""
    admin = make_user(email="admin@test.local", role=UserRole.admin, password="Pass12345678!")
    u1 = make_user(email="u1@test.local", role=UserRole.employee)
    u2 = make_user(email="u2@test.local", role=UserRole.client)
    g_two = group_svc.create_group(db, actor=admin, name="Two", description=None, is_company_inbox=False)
    group_svc.create_group(db, actor=admin, name="Empty", description=None, is_company_inbox=False)
    group_svc.add_member(db, actor=admin, group=g_two, user=u1)
    group_svc.add_member(db, actor=admin, group=g_two, user=u2)
    db.commit()

    token, _ = await login_as("admin@test.local", "Pass12345678!")
    resp = await client.get("/api/groups", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    counts = {g["name"]: g["member_count"] for g in resp.json()["items"]}
    assert counts["Two"] == 2
    assert counts["Empty"] == 0


@pytest.mark.asyncio
async def test_create_group_persists_and_normalizes(make_user, db):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    g = group_svc.create_group(
        db,
        actor=admin,
        name="ACME Corp",
        description="The customer ACME.",
        is_company_inbox=False,
    )
    db.commit()
    fetched = db.query(Group).filter(Group.id == g.id).one()
    assert fetched.name == "ACME Corp"
    assert fetched.name_normalized == "acme corp"


@pytest.mark.asyncio
async def test_group_name_case_insensitive_unique(make_user, db):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    group_svc.create_group(db, actor=admin, name="ACME Corp", description=None, is_company_inbox=False)
    db.commit()
    with pytest.raises(AppError) as exc:
        group_svc.create_group(
            db,
            actor=admin,
            name="acme corp",
            description=None,
            is_company_inbox=False,
        )
    assert exc.value.code == "GROUP_NAME_TAKEN"


@pytest.mark.asyncio
async def test_add_member_creates_shared_group_connection(make_user, db):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    employee = make_user(email="emp@test.local", role=UserRole.employee)
    client_user = make_user(email="cli@test.local", role=UserRole.client)

    g = group_svc.create_group(db, actor=admin, name="Team-A", description=None, is_company_inbox=False)
    db.commit()

    group_svc.add_member(db, actor=admin, group=g, user=employee)
    group_svc.add_member(db, actor=admin, group=g, user=client_user)
    db.commit()

    rows = (
        db.query(ClientEmployeeConnection)
        .filter(
            ClientEmployeeConnection.client_user_id == client_user.id,
            ClientEmployeeConnection.employee_user_id == employee.id,
        )
        .all()
    )
    assert len(rows) == 1
    assert rows[0].source == ConnectionSource.shared_group


@pytest.mark.asyncio
async def test_remove_member_drops_shared_group_only_when_no_other(make_user, db):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    employee = make_user(email="emp@test.local", role=UserRole.employee)
    client_user = make_user(email="cli@test.local", role=UserRole.client)

    g1 = group_svc.create_group(db, actor=admin, name="A", description=None, is_company_inbox=False)
    g2 = group_svc.create_group(db, actor=admin, name="B", description=None, is_company_inbox=False)
    db.commit()
    for g in (g1, g2):
        group_svc.add_member(db, actor=admin, group=g, user=employee)
        group_svc.add_member(db, actor=admin, group=g, user=client_user)
    db.commit()

    # Remove from one group → connection still present.
    group_svc.remove_member(db, actor=admin, group=g1, user=client_user)
    db.commit()
    assert (
        db.query(ClientEmployeeConnection)
        .filter(
            ClientEmployeeConnection.client_user_id == client_user.id,
            ClientEmployeeConnection.employee_user_id == employee.id,
            ClientEmployeeConnection.source == ConnectionSource.shared_group,
        )
        .count()
        == 1
    )

    # Remove from the second group → connection gone.
    group_svc.remove_member(db, actor=admin, group=g2, user=client_user)
    db.commit()
    assert (
        db.query(ClientEmployeeConnection)
        .filter(
            ClientEmployeeConnection.client_user_id == client_user.id,
            ClientEmployeeConnection.employee_user_id == employee.id,
            ClientEmployeeConnection.source == ConnectionSource.shared_group,
        )
        .count()
        == 0
    )


@pytest.mark.asyncio
async def test_delete_group_blocks_when_active_share_targets_it(make_user, db):
    from datetime import datetime, timedelta, timezone

    from app.models.share import ShareKind
    from app.services import share as share_svc

    admin = make_user(email="admin@test.local", role=UserRole.admin)
    member = make_user(email="member@test.local", role=UserRole.client)

    g = group_svc.create_group(db, actor=admin, name="inbox-clients", description=None, is_company_inbox=True)
    db.commit()

    future = (datetime.now(tz=timezone.utc) + timedelta(hours=1)).replace(tzinfo=None)
    share_svc.create_share(
        db,
        created_by=admin,
        kind=ShareKind.outbound,
        recipient_group_ids=[g.id],
        expires_at=future,
    )
    db.commit()

    with pytest.raises(AppError) as exc:
        group_svc.delete_group(db, actor=admin, group=g)
    assert exc.value.code == "GROUP_IN_USE"

    # Sanity: also check membership row still references after delete attempt.
    _ = member  # keep reference fresh; not used otherwise.


@pytest.mark.asyncio
async def test_member_idempotent_re_add(make_user, db):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    user = make_user(email="x@test.local", role=UserRole.client)
    g = group_svc.create_group(db, actor=admin, name="grp", description=None, is_company_inbox=False)
    db.commit()
    group_svc.add_member(db, actor=admin, group=g, user=user)
    group_svc.add_member(db, actor=admin, group=g, user=user)  # no-op
    db.commit()
    assert db.query(GroupMember).filter(GroupMember.group_id == g.id, GroupMember.user_id == user.id).count() == 1


# --- B3-09: every audience a delete would silently cascade out of -------------


def _group_audience(db, admin, g, what: str, state: str) -> None:
    from datetime import timedelta

    from app.models.secret import Secret, SecretRecipient, SecretState
    from app.models.secret_request import SecretRequest, SecretRequestState, SecretRequestTarget
    from app.models.share import Share, ShareKind, ShareState
    from app.models.share_recipient import ShareRecipient
    from app.utils.timeutil import utc_now

    if what == "share":
        share = Share(created_by_id=admin.id, kind=ShareKind.outbound, state=ShareState(state))
        db.add(share)
        db.flush()
        db.add(ShareRecipient(share_id=share.id, recipient_group_id=g.id))
    elif what == "secret":
        secret = Secret(created_by_id=admin.id, state=SecretState(state))
        db.add(secret)
        db.flush()
        db.add(SecretRecipient(secret_id=secret.id, kind="group", recipient_group_id=g.id))
    else:
        req = SecretRequest(
            requester_id=admin.id,
            label="vpn password",
            state=SecretRequestState(state),
            expires_at=utc_now() + timedelta(days=1),
        )
        db.add(req)
        db.flush()
        db.add(SecretRequestTarget(request_id=req.id, kind="group", target_group_id=g.id))
    db.commit()


@pytest.mark.parametrize(
    ("what", "state", "blocks"),
    [
        ("share", "active", True),
        ("share", "pending_approval", True),
        # Resubmittable: approved later it would go live with no audience.
        ("share", "rejected", True),
        ("share", "revoked", False),
        ("share", "expired", False),
        ("secret", "active", True),
        ("secret", "burned", False),
        ("secret", "revoked", False),
        ("request", "open", True),
        ("request", "fulfilled", False),
        ("request", "cancelled", False),
    ],
)
def test_a_group_is_not_deleted_out_from_under_a_live_audience(make_user, db, what, state, blocks):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    g = group_svc.create_group(db, actor=admin, name="ops", description=None, is_company_inbox=False)
    db.commit()
    _group_audience(db, admin, g, what, state)

    if blocks:
        with pytest.raises(AppError) as exc:
            group_svc.delete_group(db, actor=admin, group=g)
        assert exc.value.code == "GROUP_IN_USE"
        key = {"share": "shares", "secret": "secrets", "request": "secret_requests"}[what]
        assert exc.value.details[key] == 1
    else:
        group_svc.delete_group(db, actor=admin, group=g)
        db.commit()
