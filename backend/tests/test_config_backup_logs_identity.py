"""A logs import without the users category maps a row's person by the email
the export recorded, never by the bare id.

The user columns of the log tables (an audit row's actor, a mail's recipient, a
download's user, a bell notification's owner) hold ids. Without the users
category there is no id map, and the import kept any id that merely had a
local row - so another instance's logs put alice's sign-ins, mail and bell
notifications on whoever holds alice's NUMBER here. The same rule as the
allowlists (audit B6-07): the export records who each id is, and an id it does
not name, or whose email no account here has, is detached (or, for a
notification, which has no meaning without its owner, dropped) and counted.
"""

from __future__ import annotations

import json

from app.models.audit_log import AuditEventType, AuditLog
from app.models.email_log import EmailLog
from app.models.notification import Notification, NotificationCategory
from app.models.user import User, UserRole
from app.services import config_backup as cb
from tests.test_config_backup import _admin, _fresh_session


def _user(db, email: str) -> User:
    u = User(email=email, password_hash="h", display_name=email.split("@")[0], role=UserRole.employee)
    db.add(u)
    db.commit()
    return u


def _alices_logs(db, alice: User) -> None:
    db.add_all(
        [
            AuditLog(event_type=AuditEventType.login_success.value, actor_user_id=alice.id, ip="203.0.113.7"),
            EmailLog(recipient_email=alice.email, recipient_user_id=alice.id, subject="for alice"),
            Notification(user_id=alice.id, category=NotificationCategory.share_created, payload_json={"t": "alice"}),
        ]
    )
    db.commit()


def _export_from_a(*, who_is_on_a=("alice@a.test",)):
    """Instance A: admin first, then alice."""
    src = _fresh_session()
    _admin(src, email="admin@a.test")
    people = [_user(src, e) for e in who_is_on_a]
    _alices_logs(src, people[0])
    raw = cb.build_backup(src, categories=["logs"], secret_mode="exclude", passphrase=None, include_env=False)
    return raw, people[0].id


def _import_on(tgt, raw, actor):
    summary = cb.apply_backup(tgt, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    tgt.commit()
    return summary


def test_a_row_follows_its_person_not_its_number():
    raw, alice_id_on_a = _export_from_a()
    tgt = _fresh_session()
    actor = _admin(tgt, email="admin@b.test")
    bob = _user(tgt, "bob@b.test")
    alice = _user(tgt, "alice@a.test")
    assert bob.id == alice_id_on_a, "the premise: alice's number is bob's here"

    _import_on(tgt, raw, actor)

    login = tgt.query(AuditLog).filter(AuditLog.event_type == AuditEventType.login_success.value).one()
    assert login.actor_user_id == alice.id
    assert tgt.query(EmailLog).filter(EmailLog.subject == "for alice").one().recipient_user_id == alice.id
    assert [n.user_id for n in tgt.query(Notification).all()] == [alice.id]


def test_a_person_with_no_account_here_is_detached_and_their_bell_dropped():
    raw, alice_id_on_a = _export_from_a()
    tgt = _fresh_session()
    actor = _admin(tgt, email="admin@b.test")
    bob = _user(tgt, "bob@b.test")
    assert bob.id == alice_id_on_a

    summary = _import_on(tgt, raw, actor)

    login = tgt.query(AuditLog).filter(AuditLog.event_type == AuditEventType.login_success.value).one()
    assert login.actor_user_id is None, "alice's sign-in was put on bob"
    assert tgt.query(EmailLog).filter(EmailLog.subject == "for alice").one().recipient_user_id is None
    assert tgt.query(Notification).count() == 0, "alice's bell notification was handed to bob"
    assert any("no account here has" in w for w in summary.warnings), summary.warnings


def test_a_backup_that_names_nobody_trusts_no_number():
    """A backup made before the export recorded who the ids are."""
    raw, alice_id_on_a = _export_from_a()
    doc = json.loads(raw)
    del doc["payload"]["logs"]["log_users"]
    tgt = _fresh_session()
    actor = _admin(tgt, email="admin@b.test")
    bob = _user(tgt, "bob@b.test")
    assert bob.id == alice_id_on_a

    _import_on(tgt, json.dumps(doc).encode(), actor)

    assert tgt.query(AuditLog).filter(AuditLog.actor_user_id == bob.id).count() == 0
    assert tgt.query(Notification).count() == 0


def test_the_recorded_names_are_not_counted_as_a_log_table():
    raw, _ = _export_from_a()
    tgt = _fresh_session()
    actor = _admin(tgt, email="admin@b.test")
    parsed = cb.parse_backup(raw, passphrase=None)

    preview = cb.preview_backup(tgt, parsed, actor=actor)
    summary = _import_on(tgt, raw, actor)

    expected = {"audit_log", "email_log", "download_log", "login_attempts", "notifications"}
    assert set(preview.counts["logs"]) == expected
    assert set(summary.counts["logs"]) == expected
