"""M6: a malformed-but-parseable config backup is rejected up front (before the
irreversible active-share invalidation), not applied half-way."""
from __future__ import annotations

import pytest

from app.middleware.errors import AppError
from app.models.user import UserRole
from app.services.config_backup import _validate_backup_payload


def test_rejects_bad_notification_category(make_user, db):
    actor = make_user(email="admin@test.local", role=UserRole.admin)
    with pytest.raises(AppError) as e:
        _validate_backup_payload(
            {
                "users": {
                    "users": [{"email": "a@b.c"}],
                    "user_notification_preferences": [
                        {"user_id": 1, "category": "NOT_A_CATEGORY", "channel": "both"}
                    ],
                }
            },
            actor,
        )
    assert e.value.code == "BACKUP_CORRUPT"


def test_rejects_user_missing_email(make_user, db):
    actor = make_user(email="admin@test.local", role=UserRole.admin)
    with pytest.raises(AppError) as e:
        _validate_backup_payload({"users": {"users": [{"display_name": "x"}]}}, actor)
    assert e.value.code == "BACKUP_CORRUPT"


def test_accepts_minimal_valid_payload(make_user, db):
    actor = make_user(email="admin@test.local", role=UserRole.admin)
    # Should not raise.
    _validate_backup_payload(
        {
            "users": {
                "users": [{"email": "a@b.c"}],
                "user_notification_preferences": [
                    {"user_id": 1, "category": "share_created", "channel": "both"}
                ],
            },
            "groups": {"groups": [{"id": 1, "name": "G", "name_normalized": "g"}]},
        },
        actor,
    )


@pytest.mark.parametrize(
    "topic",
    ["x" * 41, "", 7, None, ["av_scan_failed"]],
    ids=["too long for the column", "empty", "a number", "null", "a list"],
)
def test_rejects_a_topic_preference_whose_topic_cannot_be_stored(make_user, db, topic):
    """`topic` is the one free-text column among the preference rows. Only its
    presence was checked, so one that does not fit failed at flush - after the
    import had already invalidated every active share."""
    actor = make_user(email="admin@test.local", role=UserRole.admin)
    with pytest.raises(AppError) as e:
        _validate_backup_payload(
            {
                "users": {
                    "users": [{"email": "a@b.c"}],
                    "user_notification_topic_preferences": [
                        {"user_id": 1, "category": "ops_alert", "topic": topic, "channel": "both"}
                    ],
                }
            },
            actor,
        )
    assert e.value.code == "BACKUP_CORRUPT"


def test_accepts_a_topic_preference_that_fits(make_user, db):
    actor = make_user(email="admin@test.local", role=UserRole.admin)
    _validate_backup_payload(
        {
            "users": {
                "users": [{"email": "a@b.c"}],
                "user_notification_topic_preferences": [
                    {"user_id": 1, "category": "ops_alert", "topic": "x" * 40, "channel": "both"}
                ],
            }
        },
        actor,
    )

