"""The erasure's audit scrub finds an address in every form the log stores it in.

`audit_log.extra` is a JSON column serialised by json.dumps with its default
`ensure_ascii`, so `jürgen@müller.de` is stored as `j\\u00fcrgen@m\\u00fcller.de`
and the LIKE on the plain address never matched it: the invite rows kept a
non-ASCII address after an erasure whose receipt said the addresses were gone.
And a bounce is filed under the first 64 characters of the address, because
`target_id` is a VARCHAR(64) - which no exact comparison with the address
matches (audit B8-02 / B6-04).
"""

from __future__ import annotations

from sqlalchemy import String, cast, event

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import User, UserRole
from app.services import erasure
from app.services.audit import record_audit_event

_UMLAUT = "jürgen@müller.de"
_ESCAPED = "j\\u00fcrgen@m\\u00fcller.de"


def _stored_metadata(db) -> list[str]:
    return [raw for (raw,) in db.query(cast(AuditLog.extra, String)).all() if raw]


def _invite_rows(db, admin, address):
    for event_type in (AuditEventType.invite_created, AuditEventType.invite_revoked):
        record_audit_event(
            db,
            event_type=event_type,
            actor_user_id=admin.id,
            target_type="invite",
            target_id=7,
            metadata={"email": address, "target_role": "client"},
        )
    db.commit()


def test_a_non_ascii_address_is_scrubbed_from_the_audit_metadata(db, make_user):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    subject = make_user(email=_UMLAUT, role=UserRole.client)
    _invite_rows(db, admin, subject.email)
    # The premise: what is stored is the escaped form, not the address.
    assert any(_ESCAPED in raw for raw in _stored_metadata(db)), _stored_metadata(db)

    result = erasure.erase_user(db, actor=admin, target=subject)
    db.commit()

    rows = (
        db.query(AuditLog)
        .filter(AuditLog.event_type.in_((AuditEventType.invite_created.value, AuditEventType.invite_revoked.value)))
        .all()
    )
    assert len(rows) == 2
    assert [r.extra["email"] for r in rows] == ["[erased]", "[erased]"]
    assert not any(_ESCAPED in raw or _UMLAUT in raw for raw in _stored_metadata(db))
    assert result["pii_purged"]["audit_log_scrubbed"] == 2


def test_an_ascii_address_is_still_scrubbed(db, make_user):
    """The control: both forms are the same string for an ASCII address."""
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    subject = make_user(email="plain@test.local", role=UserRole.client)
    _invite_rows(db, admin, subject.email)

    erasure.erase_user(db, actor=admin, target=subject)
    db.commit()

    assert not any("plain@test.local" in raw for raw in _stored_metadata(db))


def test_a_bounce_filed_under_the_clipped_address_loses_it(db, make_user):
    from app.workers.send_email import _record_undeliverable_audit

    admin = make_user(email="admin@test.local", role=UserRole.admin)
    address = "a" * 70 + "@example.com"
    subject = make_user(email=address, role=UserRole.client)
    _record_undeliverable_audit(address, "Your share", 550, "mailbox unavailable")
    row = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.email_undeliverable.value).one()
    # The premise: the writer clipped the address to the column.
    assert row.target_id == address[:64] != address

    erasure.erase_user(db, actor=admin, target=subject)
    db.commit()
    db.expire_all()

    row = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.email_undeliverable.value).one()
    assert row.target_id == "[erased]"
    assert row.extra["to"] == "[erased]"


def test_an_unrelated_target_id_is_left_alone(db, make_user):
    """Matching a clipped target id must not turn into a prefix match: a user
    id or another address that merely starts like the subject's stays."""
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    subject = make_user(email="a" * 70 + "@example.com", role=UserRole.client)
    others = {"a", "a" * 63, "a" * 63 + "b"}
    for target in others:
        record_audit_event(db, event_type=AuditEventType.user_updated, actor_user_id=admin.id, target_id=target)
    db.commit()

    erasure.erase_user(db, actor=admin, target=subject)
    db.commit()

    kept = {r.target_id for r in db.query(AuditLog).filter(AuditLog.event_type == "user_updated").all()}
    assert kept == others


def test_the_like_carries_its_own_escape_character(db, make_user):
    """The escaped form is made of backslashes, and the backslash is MariaDB's
    default LIKE escape: there `\\u00fc` would read as a literal `u00fc` and
    match nothing, while SQLite (no default escape) matches. So every LIKE the
    address pass sends names its escape character - asserted on the SQL the
    ORM emits, since the harness cannot run MariaDB's LIKE."""
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    subject = make_user(email=_UMLAUT, role=UserRole.client)
    _invite_rows(db, admin, subject.email)
    statements: list[str] = []

    def _capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        erasure.erase_user(db, actor=admin, target=subject)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    likes = [s for s in statements if "metadata_json" in s and " LIKE " in s.upper()]
    assert likes, "the audit address pass sent no LIKE"
    assert all("ESCAPE" in s.upper() for s in likes), likes


# --- what is not an address at all -------------------------------------------
#
# `audit_log.extra` is free JSON, and a `logs` import of a hand-edited backup
# writes whatever the file holds. The address collection took any truthy value
# for an address, and the scrub raised TypeError on the first that is not a
# string - after the erasure's per-file commits, so that subject's erasure could
# never finish (review R3).


def test_an_email_change_row_whose_address_is_no_string_does_not_stop_the_erasure(db, make_user):
    admin = make_user(email="admin@test.local", role=UserRole.admin)
    subject = make_user(email="moved@test.local", role=UserRole.client)
    record_audit_event(
        db,
        event_type=AuditEventType.email_changed,
        actor_user_id=subject.id,
        target_type="user",
        target_id=subject.id,
        metadata={"old_email": 1234, "new_email": subject.email},
    )
    db.commit()

    assert erasure.email_change_history(db, subject.id) == {"moved@test.local"}
    erasure.erase_user(db, actor=admin, target=subject)
    db.commit()

    assert erasure.is_erased(db.get(User, subject.id))


def test_the_log_scrub_takes_only_text_for_an_address(db, make_user):
    subject = make_user(email="plain@test.local", role=UserRole.client)
    _invite_rows(db, make_user(email="admin@test.local", role=UserRole.admin), subject.email)

    erasure.scrub_subject_logs(db, subject_id=subject.id, addresses={subject.email, 1234, None})
    db.commit()

    assert not any("plain@test.local" in raw for raw in _stored_metadata(db))
