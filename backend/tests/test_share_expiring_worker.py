"""share_expiring_24h_warning worker - window correctness + idempotency."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.share import Share, ShareKind, ShareState
from app.models.share_recipient import ShareRecipient
from app.models.user import UserRole
from app.workers.share_expiring import share_expiring_24h_warning


def _now() -> datetime:
    return datetime.now(tz=timezone.utc).replace(tzinfo=None)


def _make_share(db, sender, recipient_id: int, expires_at: datetime) -> Share:
    s = Share(
        created_by_id=sender.id,
        kind=ShareKind.outbound,
        subject="Quarterly figures",
        message=None,
        expires_at=expires_at,
        state=ShareState.active,
    )
    db.add(s)
    db.flush()
    db.add(ShareRecipient(share_id=s.id, recipient_user_id=recipient_id))
    db.commit()
    return s


@pytest.mark.asyncio
async def test_marks_expiring_notified_at_and_dispatches(make_user, db, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    share = _make_share(db, sender, recipient.id, _now() + timedelta(hours=24, minutes=15))

    dispatched = []
    monkeypatch.setattr(
        "app.services.notification.dispatch",
        lambda db, **kw: dispatched.append(kw) or None,
    )
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)

    result = await share_expiring_24h_warning(None)
    assert result["notified_shares"] == 1
    # Sender + 1 user-recipient = 2 dispatches.
    assert len(dispatched) == 2

    db.expire_all()
    s_after = db.query(Share).filter(Share.id == share.id).one()
    assert s_after.expiring_notified_at is not None


@pytest.mark.asyncio
async def test_idempotent_via_expiring_notified_at(make_user, db, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    _make_share(db, sender, recipient.id, _now() + timedelta(hours=24, minutes=15))

    monkeypatch.setattr(
        "app.services.notification.dispatch",
        lambda db, **kw: None,
    )
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)
    r1 = await share_expiring_24h_warning(None)
    r2 = await share_expiring_24h_warning(None)
    assert r1["notified_shares"] == 1
    assert r2["notified_shares"] == 0  # marked, won't pick up again


@pytest.mark.asyncio
async def test_outside_window_skipped(make_user, db, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    # 3 days from now - way outside the (24h, 25h) window.
    _make_share(db, sender, recipient.id, _now() + timedelta(days=3))

    monkeypatch.setattr(
        "app.services.notification.dispatch",
        lambda db, **kw: None,
    )
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)
    r = await share_expiring_24h_warning(None)
    assert r["notified_shares"] == 0


@pytest.mark.asyncio
async def test_revoked_shares_skipped(make_user, db, monkeypatch):
    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    s = _make_share(db, sender, recipient.id, _now() + timedelta(hours=24, minutes=20))
    s.state = ShareState.revoked
    db.commit()

    monkeypatch.setattr(
        "app.services.notification.dispatch",
        lambda db, **kw: None,
    )
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)
    r = await share_expiring_24h_warning(None)
    assert r["notified_shares"] == 0


@pytest.mark.asyncio
async def test_extending_the_expiry_rearms_the_warning(make_user, db, monkeypatch):
    """The marker used to reset only when the expiry was CLEARED. A share
    that had been warned about and was then extended kept its marker, so its
    new expiry came and went without a warning - the worker filters on the
    marker being NULL and nothing else ever cleared it."""
    from app.services import share as share_svc

    sender = make_user(email="hr@test.local", role=UserRole.admin)
    recipient = make_user(email="cli@test.local", role=UserRole.client)
    share = _make_share(db, sender, recipient.id, _now() + timedelta(hours=24, minutes=15))

    monkeypatch.setattr(
        "app.services.notification.dispatch",
        lambda db, **kw: None,
    )
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)
    assert (await share_expiring_24h_warning(None))["notified_shares"] == 1

    # The worker closes the session it was handed, which detaches `share`;
    # re-attach it or the update below mutates an object nothing flushes.
    share = db.query(Share).filter(Share.id == share.id).one()

    # The owner extends by a month: the warning that fired was about a date
    # that no longer exists.
    share_svc.update_share_expiry(db, user=sender, share=share, new_expires_at=_now() + timedelta(days=30))
    db.commit()
    db.expire_all()
    assert db.query(Share).filter(Share.id == share.id).one().expiring_notified_at is None

    # ...and when the NEW expiry comes within the window it is warned about.
    share_svc.update_share_expiry(db, user=sender, share=share, new_expires_at=_now() + timedelta(hours=24, minutes=15))
    db.commit()
    assert (await share_expiring_24h_warning(None))["notified_shares"] == 1


@pytest.mark.asyncio
async def test_group_members_and_staff_are_told_in_the_bell_and_only_named_people_are_mailed(
    make_user, db, monkeypatch
):
    """A group's members were told nothing (a 50-member group would have been 50
    mails), and when a client's upload was about to end nobody in the company
    heard of it. Both are told in the bell now; mail still goes only to the
    sender and to people addressed by name."""
    from app.models.group import Group
    from app.models.group_member import GroupMember

    sender = make_user(email="hr@test.local", role=UserRole.employee)
    named = make_user(email="named@test.local", role=UserRole.client)
    member = make_user(email="member@test.local", role=UserRole.client)
    named_and_member = make_user(email="both@test.local", role=UserRole.client)
    gone = make_user(email="gone@test.local", role=UserRole.client)
    gone.is_disabled = True
    outsider = make_user(email="outsider@test.local", role=UserRole.client)
    g = Group(name="Customer", name_normalized="customer", created_by_id=sender.id)
    db.add(g)
    db.flush()
    for u in (member, named_and_member, gone):
        db.add(GroupMember(group_id=g.id, user_id=u.id))
    soon = _now() + timedelta(hours=24, minutes=15)
    out = _make_share(db, sender, named.id, soon)
    db.add(ShareRecipient(share_id=out.id, recipient_user_id=named_and_member.id))
    db.add(ShareRecipient(share_id=out.id, recipient_group_id=g.id))
    upload = Share(created_by_id=named.id, kind=ShareKind.inbound, expires_at=soon, state=ShareState.active)
    db.add(upload)
    db.commit()

    told: dict[str, dict[str, bool]] = {out.id: {}, upload.id: {}}

    def record(db, *, user, link_url, email_to=None, **kw):
        told[link_url.rsplit("/", 1)[1]][user.email] = email_to is not None

    monkeypatch.setattr("app.services.notification.dispatch", record)
    monkeypatch.setattr("app.workers.share_expiring.SessionLocal", lambda: db)

    assert (await share_expiring_24h_warning(None))["notified_shares"] == 2

    # True = mailed (and in the bell), False = the bell only.
    assert told[out.id] == {
        "hr@test.local": True,
        "named@test.local": True,
        "both@test.local": True,
        "member@test.local": False,
    }
    assert told[upload.id] == {"named@test.local": True, "hr@test.local": False}
    assert outsider.email not in told[out.id] and gone.email not in told[out.id]
