"""Erasure's address-keyed purges take the subject's records, not a lookalike
address's (audit B8-03).

`login_attempts.email`, `email_log.recipient_email` and
`inbound_messages.sender_email` carry the server's `utf8mb4_unicode_ci`, where
'ü' = 'u' and 'ß' = 'ss' (only the users, invite and secret tables moved to
`utf8mb4_bin`). The erasure selected by `IN (addresses)` on those columns, so
erasing info@muller.de also deleted the sign-in attempts of info@müller.de -
another customer - anonymised its mail log and unlinked the documents it had
mailed in, all counted in the first person's receipt.

SQLite compares binary, so the harness never saw it: this engine declares the
three columns with a collation that folds the way unicode_ci does.
"""

from __future__ import annotations

import unicodedata

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.email_log import EmailLog
from app.models.inbound_attachment import InboundAttachment
from app.models.inbound_message import InboundMessage
from app.models.login_attempt import LoginAttempt
from app.models.user import User, UserRole
from app.services import erasure

_SUBJECT = "info@muller.de"
_LOOKALIKE = "info@müller.de"


def _fold(s: str) -> str:
    s = s.lower().replace("ß", "ss")
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def _unicode_ci(a: str, b: str) -> int:
    fa, fb = _fold(a), _fold(b)
    return (fa > fb) - (fa < fb)


@pytest.fixture
def ci_db(monkeypatch):
    for col in (LoginAttempt.email, EmailLog.recipient_email, InboundMessage.sender_email):
        monkeypatch.setattr(col.property.columns[0].type, "collation", "unicode_ci")
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(eng, "connect")
    def _collation(dbapi_conn, _rec):
        dbapi_conn.create_collation("unicode_ci", _unicode_ci)

    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()
    try:
        yield db
    finally:
        db.close()


def _mailed_in(db, sender: str, key: str, uid: int) -> None:
    msg = InboundMessage(sender_email=sender, subject="docs", imap_uid=uid, uidvalidity=1, has_attachments=True)
    db.add(msg)
    db.flush()
    db.add(InboundAttachment(message_id=msg.id, filename="scan.pdf", size_bytes=1, storage_key=key))


def test_erasing_an_address_leaves_its_lookalikes_records_alone(ci_db, monkeypatch):
    db = ci_db
    admin = User(email="admin@test.local", password_hash="h", display_name="A", role=UserRole.admin)
    subject = User(email=_SUBJECT, password_hash="h", display_name="S", role=UserRole.client)
    db.add_all([admin, subject])
    db.flush()
    for uid, address in enumerate((_SUBJECT, _LOOKALIKE)):
        db.add_all(
            [
                LoginAttempt(email=address, ip="203.0.113.7", outcome="bad_password"),
                EmailLog(recipient_email=address, subject=f"to {address}", body_text="body"),
            ]
        )
        _mailed_in(db, address, key=f"inbound/{address}", uid=uid)
    db.commit()
    assert db.query(LoginAttempt).filter(LoginAttempt.email == _SUBJECT).count() == 2, "the premise: unicode_ci"
    unlinked: list[str] = []

    class _Backend:
        def delete(self, key):
            unlinked.append(key)

    monkeypatch.setattr("app.services.storage_backend.get_storage_backend", lambda: _Backend())

    erasure.erase_user(db, actor=admin, target=subject)
    db.commit()

    assert [a.email for a in db.query(LoginAttempt)] == [_LOOKALIKE]
    kept = db.query(EmailLog).filter(EmailLog.subject == f"to {_LOOKALIKE}").one()
    assert (kept.recipient_email, kept.body_text) == (_LOOKALIKE, "body")
    assert unlinked == [f"inbound/{_SUBJECT}"]
    assert [m.sender_email for m in db.query(InboundMessage).order_by(InboundMessage.id)] == [
        f"erased-{subject.id}@erased.invalid",
        _LOOKALIKE,
    ]
    assert [a.storage_key for a in db.query(InboundAttachment)] == [f"inbound/{_LOOKALIKE}"]
