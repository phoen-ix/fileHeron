"""The notice of a held share goes to exactly the people who may approve it.

`approver_user_ids` (who is told a share is waiting) and `can_approve` (who may
decide it) are one rule written twice - SQL for the fan-out, Python for the
check - and they drifted: making approvers staff-only (2026-11-22) changed
`can_approve` alone, so a client named on the list or in a listed group was
still mailed every held share's sender, subject and link (B3-02). This test
reads both sides rather than restating either.
"""

from __future__ import annotations

import json

import pytest

from app.models.user import UserRole
from app.services import group as group_svc
from app.services import settings as settings_svc
from app.services import share_approval as approval_svc

K = settings_svc.Keys


@pytest.mark.parametrize("mode", ["admins_only", "employees_admins"])
def test_the_notice_goes_to_exactly_those_who_may_approve(make_user, db, mode):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    listed = make_user(email="listed@test.local", role=UserRole.employee)
    grouped = make_user(email="grouped@test.local", role=UserRole.employee)
    other = make_user(email="other@test.local", role=UserRole.employee)
    listed_client = make_user(email="listed-client@test.local", role=UserRole.client)
    grouped_client = make_user(email="grouped-client@test.local", role=UserRole.client)
    plain_client = make_user(email="plain-client@test.local", role=UserRole.client)
    team = group_svc.create_group(db, actor=admin, name="Reviewers", description=None, is_company_inbox=False)
    for member in (grouped, grouped_client):
        group_svc.add_member(db, actor=admin, group=team, user=member)
    for key, value in (
        (K.SHARE_APPROVAL_ENABLED, "true"),
        (K.SHARE_APPROVAL_APPROVER_MODE, mode),
        (K.SHARE_APPROVAL_APPROVER_USERS, json.dumps([listed.id, listed_client.id])),
        (K.SHARE_APPROVAL_APPROVER_GROUPS, json.dumps([team.id])),
    ):
        settings_svc.set_value(db, key=key, value=value, actor=None)
    db.commit()

    everyone = (admin, listed, grouped, other, listed_client, grouped_client, plain_client)
    may = {u.id for u in everyone if approval_svc.can_approve(db, u)}
    assert approval_svc.approver_user_ids(db) == may
    assert {admin.id, listed.id, grouped.id} <= may
    assert not may & {listed_client.id, grouped_client.id}
