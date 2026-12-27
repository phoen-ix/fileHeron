"""The inbound model: client → the whole company.

- Inbound shares store no recipient rows; the audience is resolved at read time.
- Every employee/admin can see + download any inbound share (the company).
- A client can see + download the uploads of fellow members of a group whose
  members see each other's uploads (`groups.members_see_uploads`), not of any
  other client; their own go to their outbox, not inbox.
- A client submission notifies all staff (not the creator, not other clients).
"""

from __future__ import annotations

from app.models.notification import Notification, NotificationCategory
from app.models.share import Share, ShareKind
from app.models.share_recipient import ShareRecipient
from app.models.user import UserRole
from app.services import group as group_svc
from app.services import share as share_svc

from ._share_helpers import land_file_and_announce


def _inbound(db, creator) -> Share:
    """Create AND land a file: the `share_created` announcement is deferred
    until the uploads arrive, because a share is empty at create time
    (audit #2)."""
    s = share_svc.create_share(db, created_by=creator, kind=ShareKind.inbound, expires_at=None)
    land_file_and_announce(db, s, creator)
    db.commit()
    return s


def test_inbound_stores_no_recipient_rows(make_user, db):
    c = make_user(email="c@test.local", role=UserRole.client)
    s = _inbound(db, c)
    assert s.kind == ShareKind.inbound
    assert db.query(ShareRecipient).filter(ShareRecipient.share_id == s.id).count() == 0


def test_authorization_matrix(make_user, db):
    c = make_user(email="c1@test.local", role=UserRole.client)
    s = _inbound(db, c)
    admin = make_user(email="a@test.local", role=UserRole.admin)
    emp = make_user(email="e@test.local", role=UserRole.employee)
    stranger = make_user(email="c2@test.local", role=UserRole.client)  # no shared group

    assert share_svc.is_authorized_to_download(db, user=admin, share=s) is True
    assert share_svc.is_authorized_to_download(db, user=emp, share=s) is True
    assert share_svc.is_authorized_to_download(db, user=c, share=s) is True  # creator
    assert share_svc.is_authorized_to_download(db, user=stranger, share=s) is False


def _two_clients_in_a_group(make_user, db, *, see_uploads: bool):
    admin = make_user(email="a@test.local", role=UserRole.admin)
    c1 = make_user(email="c1@test.local", role=UserRole.client)
    c2 = make_user(email="c2@test.local", role=UserRole.client)
    g = group_svc.create_group(db, actor=admin, name="acme", description=None, members_see_uploads=see_uploads)
    group_svc.add_member(db, actor=admin, group=g, user=c1)
    group_svc.add_member(db, actor=admin, group=g, user=c2)
    db.commit()
    return c1, c2


def test_a_fellow_member_sees_and_downloads_where_the_group_shows_uploads(make_user, db):
    c1, c2 = _two_clients_in_a_group(make_user, db, see_uploads=True)
    s = _inbound(db, c1)

    assert share_svc.is_authorized_to_download(db, user=c2, share=s) is True
    # c2 sees it in inbox; c1 sees own only in outbox (not inbox).
    inbox_c2, _ = share_svc.list_shares_for_user(db, user=c2, box="inbox")
    assert s.id in {r.id for r in inbox_c2}
    outbox_c1, _ = share_svc.list_shares_for_user(db, user=c1, box="outbox")
    assert s.id in {r.id for r in outbox_c1}
    inbox_c1, _ = share_svc.list_shares_for_user(db, user=c1, box="inbox")
    assert s.id not in {r.id for r in inbox_c1}


def test_sharing_a_group_alone_shows_nothing(make_user, db):
    """A new group starts closed: the admin opens it, never the membership."""
    c1, c2 = _two_clients_in_a_group(make_user, db, see_uploads=False)
    s = _inbound(db, c1)

    assert share_svc.is_authorized_to_download(db, user=c2, share=s) is False
    inbox_c2, _ = share_svc.list_shares_for_user(db, user=c2, box="inbox")
    assert s.id not in {r.id for r in inbox_c2}


def test_non_peer_client_cannot_see(make_user, db):
    c1 = make_user(email="c1@test.local", role=UserRole.client)
    c2 = make_user(email="c2@test.local", role=UserRole.client)  # no shared group
    s = _inbound(db, c1)
    assert share_svc.is_authorized_to_download(db, user=c2, share=s) is False
    inbox_c2, _ = share_svc.list_shares_for_user(db, user=c2, box="inbox")
    assert s.id not in {r.id for r in inbox_c2}


def test_staff_inbox_sees_all_inbound(make_user, db):
    emp = make_user(email="e@test.local", role=UserRole.employee)
    c1 = make_user(email="c1@test.local", role=UserRole.client)
    s = _inbound(db, c1)
    inbox_emp, _ = share_svc.list_shares_for_user(db, user=emp, box="inbox")
    assert s.id in {r.id for r in inbox_emp}


def test_inbound_notifies_all_staff_only(make_user, db):
    admin = make_user(email="a@test.local", role=UserRole.admin)
    emp = make_user(email="e@test.local", role=UserRole.employee)
    c1 = make_user(email="c1@test.local", role=UserRole.client)
    c2 = make_user(email="c2@test.local", role=UserRole.client)
    g = group_svc.create_group(db, actor=admin, name="acme", description=None, members_see_uploads=True)
    group_svc.add_member(db, actor=admin, group=g, user=c1)
    group_svc.add_member(db, actor=admin, group=g, user=c2)
    db.commit()
    _inbound(db, c1)

    notified = {
        r.user_id
        for r in db.query(Notification).filter(Notification.category == NotificationCategory.share_created).all()
    }
    assert admin.id in notified
    assert emp.id in notified
    assert c1.id not in notified  # creator not notified
    assert c2.id not in notified  # a fellow member who sees it is not notified
