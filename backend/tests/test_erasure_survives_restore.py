"""A config-backup import must not resurrect a subject erased under Art.17.

These two modules never met. `test_erasure_*.py` never touches `config_backup`;
`test_config_backup_*.py` never touches `erasure`. So nothing covered the seam,
and the seam was open:

`apply_backup`'s identity upsert matches on EMAIL. An erased row's email is the
`erased-<id>@erased.invalid` tombstone, so a backup taken BEFORE the erasure
matched nothing, INSERTed a fresh row carrying the subject's original email,
display name and password hash, and step 5 then purged the tombstone for not
appearing in the backup. What survived was the RECEIPT - `_preserved_audit_rows`
keeps every `user_erased` row "whatever its age", because "restoring a config
backup is not a licence" to lose it - pointing at a live, log-in-able account.

The receipt said the person was erased and the database said otherwise.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.download_log import DownloadLog
from app.models.email_log import EmailLog
from app.models.file import File, FileState
from app.models.login_attempt import LoginAttempt
from app.models.notification import Notification, NotificationCategory
from app.models.share import Share, ShareKind, ShareState
from app.models.user import User, UserRole
from app.services import config_backup as cb
from app.services import erasure
from app.utils.crypto import argon2_hash, normalize_email
from app.utils.timeutil import utc_now
from tests.test_config_backup import _admin, _fresh_session

_CATS = ["users"]


def _seed_subject(db, *, email="subject@test.local") -> User:
    u = User(
        email=normalize_email(email),
        password_hash=argon2_hash("original-secret"),
        display_name="Real Name",
        role=UserRole.client,
    )
    db.add(u)
    db.commit()
    return u


def _backup_then_erase_then_import():
    """Backup taken BEFORE the erasure, imported AFTER it - onto the same
    instance, which is the case that actually occurs."""
    db = _fresh_session()
    actor = _admin(db)
    subject = _seed_subject(db)
    subject_id = subject.id

    raw = cb.build_backup(
        db,
        categories=_CATS,
        secret_mode="exclude",
        passphrase=None,
        include_env=False,
    )

    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()

    parsed = cb.parse_backup(raw, passphrase=None)
    summary = cb.apply_backup(db, parsed=parsed, actor=actor, request=None)
    db.commit()
    return db, subject_id, summary


def test_the_erased_subject_is_not_recreated():
    db, subject_id, _ = _backup_then_erase_then_import()
    assert db.query(User).filter(User.email == "subject@test.local").one_or_none() is None, (
        "the import resurrected an erased subject"
    )


def test_the_tombstone_survives_the_import():
    """Step 5 purges every local user absent from the backup, and a tombstone
    is absent by construction - it did not exist when the backup was taken."""
    db, subject_id, _ = _backup_then_erase_then_import()
    row = db.query(User).filter(User.id == subject_id).one_or_none()
    assert row is not None, "the import deleted the erasure tombstone"
    assert erasure.is_erased(row)
    assert row.display_name == "[erased]"
    assert row.password_hash == ""


def test_the_original_credentials_do_not_come_back():
    db, subject_id, _ = _backup_then_erase_then_import()
    row = db.query(User).filter(User.id == subject_id).one()
    assert row.password_hash == "", "the subject's password hash was restored"
    assert "Real Name" not in (row.display_name or "")


def test_the_operator_is_told_the_restore_came_back_short():
    """A restore that silently omits rows is worse than one that reports it."""
    _db, _sid, summary = _backup_then_erase_then_import()
    assert summary.counts.get("users_skipped_erased") == 1
    assert any("right to erasure" in w for w in summary.warnings), summary.warnings


def test_an_ordinary_user_is_still_restored():
    """The control. Without it every assertion above is satisfied by an import
    that restores nobody at all."""
    db = _fresh_session()
    _admin(db)
    _seed_subject(db, email="keeper@test.local")
    raw = cb.build_backup(
        db,
        categories=_CATS,
        secret_mode="exclude",
        passphrase=None,
        include_env=False,
    )
    tgt = _fresh_session()
    tgt_actor = _admin(tgt)
    parsed = cb.parse_backup(raw, passphrase=None)
    cb.apply_backup(tgt, parsed=parsed, actor=tgt_actor, request=None)
    tgt.commit()
    assert tgt.query(User).filter(User.email == "keeper@test.local").one_or_none() is not None


# --- the logs category (audit B6-01) -----------------------------------------
#
# The same seam one table further: step 7 reloads the backup's five log tables,
# and a backup taken before the erasure still holds the subject's sign-in
# attempts, mail, download IPs, audit IPs, addresses and filenames, and their
# bell notifications - everything the erasure had removed, while the receipt
# survived to say it was gone.

_SUBJECT_IP = "203.0.113.7"
_KEEPER_IP = "198.51.100.9"


def _seed_logs(db, admin, person, *, ip: str) -> None:
    """One row of every kind the `logs` category carries, naming `person`."""
    tag = person.email.split("@")[0]
    share = Share(created_by_id=admin.id, kind=ShareKind.outbound, state=ShareState.expired)
    db.add(share)
    db.flush()
    f = File(
        share_id=share.id,
        original_filename="contract.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        state=FileState.deleted,
        uploaded_by_id=admin.id,
    )
    db.add(f)
    db.flush()
    db.add_all(
        [
            LoginAttempt(email=person.email, ip=ip, outcome="success"),
            EmailLog(recipient_email=person.email, recipient_user_id=person.id, subject=f"for {tag}", body_text=tag),
            # Mailed before they had an account: no FK, the address only.
            EmailLog(recipient_email=person.email, subject=f"invite {tag}", body_text=tag),
            DownloadLog(file_id=f.id, share_id=share.id, accessed_by_user_id=person.id, ip=ip, ua_fingerprint_hash=tag),
            AuditLog(event_type=AuditEventType.login_success.value, actor_user_id=person.id, ip=ip),
            AuditLog(
                event_type=AuditEventType.invite_created.value,
                actor_user_id=admin.id,
                target_type="invite",
                target_id="1",
                extra={"email": person.email},
            ),
            AuditLog(
                event_type=AuditEventType.file_finalized.value,
                actor_user_id=person.id,
                target_type="file",
                target_id=f.id,
                extra={"filename": f"{tag}-medical.pdf"},
            ),
            Notification(user_id=person.id, category=NotificationCategory.share_created, payload_json={"t": tag}),
        ]
    )
    db.commit()


def _the_five_tables(db) -> str:
    rows = []
    for model in (AuditLog, EmailLog, DownloadLog, LoginAttempt, Notification):
        rows += [json.dumps(cb._row_to_dict(r), default=str) for r in db.query(model).all()]
    return "\n".join(rows)


def _traces(tag: str, ip: str) -> tuple[str, ...]:
    """What `_seed_logs` wrote about one person, as `_the_five_tables` renders it."""
    return (
        f"{tag}@test.local",
        ip,
        f"{tag}-medical.pdf",
        f'"body_text": "{tag}"',
        f'"ua_fingerprint_hash": "{tag}"',
        f'"subject": "for {tag}"',
        f'"subject": "invite {tag}"',
        f'"payload_json": {{"t": "{tag}"}}',
    )


def _logs_restore(db, categories):
    actor = _admin(db)
    subject = _seed_subject(db)
    keeper = _seed_subject(db, email="keeper@test.local")
    _seed_logs(db, actor, subject, ip=_SUBJECT_IP)
    _seed_logs(db, actor, keeper, ip=_KEEPER_IP)
    raw = cb.build_backup(db, categories=categories, secret_mode="exclude", passphrase=None, include_env=False)

    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()
    # The premise: the erasure did clear them before the import.
    assert "subject@test.local" not in _the_five_tables(db)

    summary = cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()
    return subject.id, summary


@pytest.mark.parametrize("categories", [["users", "logs"], ["logs"]])
def test_a_logs_import_does_not_bring_the_erased_subject_back(db, categories):
    subject_id, _summary = _logs_restore(db, categories)

    everything = _the_five_tables(db)
    for trace in _traces("subject", _SUBJECT_IP):
        assert trace not in everything, f"the import restored {trace!r}"
    assert db.query(Notification).filter(Notification.user_id == subject_id).count() == 0
    # The receipt is still there, and still true.
    assert db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.user_erased.value).count() == 1


@pytest.mark.parametrize("categories", [["users", "logs"], ["logs"]])
def test_the_other_users_logs_are_restored_untouched(db, categories):
    """The control: an import that restored no logs at all passes the test
    above."""
    _logs_restore(db, categories)

    everything = _the_five_tables(db)
    for trace in _traces("keeper", _KEEPER_IP):
        assert trace in everything, f"the import lost {trace!r}"
    assert db.query(LoginAttempt).filter(LoginAttempt.email == "keeper@test.local").count() == 1


def test_the_operator_is_told_the_logs_were_scrubbed_again(db):
    _sid, summary = _logs_restore(db, ["users", "logs"])
    assert any("1 user(s) erased on this instance were scrubbed again" in w for w in summary.warnings), summary.warnings


def test_without_the_users_the_operator_is_told_what_could_not_be_matched(db):
    _sid, summary = _logs_restore(db, ["logs"])
    assert any("could not be matched" in w for w in summary.warnings), summary.warnings


def _erased_yesterday(db, actor, subject) -> None:
    """Erase `subject`, dated the day before, so that every backup taken from
    here on carries a stamp after it."""
    erasure.erase_user(db, actor=actor, target=subject)
    db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.user_erased.value).update(
        {AuditLog.created_at: utc_now() - timedelta(days=1)}, synchronize_session=False
    )
    db.commit()


@pytest.mark.parametrize("categories", [["users", "logs"], ["logs"]])
def test_a_backup_taken_after_the_erasure_comes_back_as_the_erasure_left_it(db, categories):
    """Scrubbing again is idempotent: what the erasure kept without the person
    - the mail rows that keep per-flow counts, the download row on the
    tombstone that keeps the sender's history - is restored and stays, and
    nothing of the person comes back."""
    actor = _admin(db)
    subject = _seed_subject(db)
    _seed_logs(db, actor, subject, ip=_SUBJECT_IP)
    _erased_yesterday(db, actor, subject)
    raw = cb.build_backup(db, categories=categories, secret_mode="exclude", passphrase=None, include_env=False)

    cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()

    assert "subject@test.local" not in _the_five_tables(db)
    assert db.query(EmailLog).filter(EmailLog.recipient_email == f"erased-{subject.id}@erased.invalid").count() == 2
    assert db.query(DownloadLog).filter(DownloadLog.accessed_by_user_id == subject.id).count() == 1


@pytest.mark.parametrize("categories", [["users", "logs"], ["logs"]])
def test_a_backup_taken_after_the_erasure_cannot_bring_back_what_an_earlier_restore_did(db, categories):
    """The scrub ran only for subjects erased after the backup's `created_at`,
    a value nothing in the file protects. A logs restore made before this fix
    (v2.36.0, or after a rollback to it) put the subject's rows back on their
    tombstone; every backup exported after that is stamped after the erasure
    and carries them, so its import restored them unscrubbed (review R3)."""
    actor = _admin(db)
    subject = _seed_subject(db)
    keeper = _seed_subject(db, email="keeper@test.local")
    _seed_logs(db, actor, keeper, ip=_KEEPER_IP)
    _erased_yesterday(db, actor, subject)
    # What that restore left behind: the person's rows, on the tombstone's id.
    _seed_logs(db, actor, SimpleNamespace(id=subject.id, email="subject@test.local"), ip=_SUBJECT_IP)
    raw = cb.build_backup(db, categories=categories, secret_mode="exclude", passphrase=None, include_env=False)

    cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()

    everything = _the_five_tables(db)
    for trace in _traces("subject", _SUBJECT_IP):
        assert trace not in everything, f"the import restored {trace!r}"
    for trace in _traces("keeper", _KEEPER_IP):
        assert trace in everything, f"the import lost {trace!r}"


def test_an_email_change_row_whose_address_is_no_string_does_not_stop_the_import(db):
    """A hand-edited `logs` backup can put any JSON in an audit row. The scrub
    took every truthy value of an email change for an address and raised in
    step 7 - after the import's destructive commits (review R3)."""
    actor = _admin(db)
    subject = _seed_subject(db)
    raw = cb.build_backup(db, categories=["logs"], secret_mode="exclude", passphrase=None, include_env=False)
    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()
    doc = json.loads(raw)
    doc["payload"]["logs"]["audit_log"].append(
        {
            "event_type": AuditEventType.email_changed.value,
            "target_type": "user",
            "target_id": str(subject.id),
            "extra": {"old_email": 1234, "new_email": ["subject@test.local"]},
            "created_at": {"__dt__": utc_now().isoformat()},
        }
    )

    summary = cb.apply_backup(
        db, parsed=cb.parse_backup(json.dumps(doc).encode(), passphrase=None), actor=actor, request=None
    )
    db.commit()

    assert any("scrubbed again" in w for w in summary.warnings), summary.warnings


def test_an_address_the_subject_had_moved_away_from_is_scrubbed_too(db):
    """The backup's users carry only the current address; sign-in attempts
    under the previous one are matched through the email-change history the
    logs themselves carry - the same two sources the erasure reads."""
    actor = _admin(db)
    subject = _seed_subject(db)
    db.add_all(
        [
            AuditLog(
                event_type=AuditEventType.email_changed.value,
                actor_user_id=subject.id,
                target_type="user",
                target_id=str(subject.id),
                extra={"old_email": "before@test.local", "new_email": subject.email},
            ),
            LoginAttempt(email="before@test.local", ip=_SUBJECT_IP, outcome="bad_password"),
        ]
    )
    db.commit()
    raw = cb.build_backup(db, categories=["users", "logs"], secret_mode="exclude", passphrase=None, include_env=False)
    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()

    cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
    db.commit()

    everything = _the_five_tables(db)
    assert "before@test.local" not in everything
    assert _SUBJECT_IP not in everything


# --- the receipt itself travels in the logs (audit B6-05) --------------------


def test_restoring_a_logs_backup_taken_after_the_erasure_keeps_one_receipt(db):
    """The backup's logs carry the `user_erased` row the import also preserves
    from the live table. The dedup keyed the preserved copy on the ENCODED
    `created_at` (`{"__dt__": ...}`) and the reloaded one on its isoformat, so
    they never matched and every restore added another receipt."""
    actor = _admin(db)
    subject = _seed_subject(db)
    erasure.erase_user(db, actor=actor, target=subject)
    db.commit()
    raw = cb.build_backup(db, categories=["logs"], secret_mode="exclude", passphrase=None, include_env=False)

    for _ in range(2):
        cb.apply_backup(db, parsed=cb.parse_backup(raw, passphrase=None), actor=actor, request=None)
        db.commit()

    receipts = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.user_erased.value).all()
    assert [r.target_id for r in receipts] == [str(subject.id)]
