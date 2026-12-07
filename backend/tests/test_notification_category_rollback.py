"""A category this build does not know is loaded, not raised on (audit B8-04).

New categories need no migration because the columns are plain strings. But a
non-native `SAEnum` raises LookupError when it LOADS a value the running code
lacks, and a Rollback runs the previous release on the same rows: one
notification of a category added since, or one saved preference for it, made
every read of that user's rows fail until retention removed them.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.models.notification import Notification, NotificationCategory
from app.models.user import UserRole
from app.models.user_notification_preference import UserNotificationPreference
from app.services import config_backup as cb

_FUTURE = "a_category_from_a_newer_release"
_PASSWORD = "Pass12345678!"


def _rows_from_a_newer_release(db, user_id: int) -> None:
    db.execute(
        text("INSERT INTO notifications (user_id, category, payload_json, created_at) VALUES (:u, :c, '{}', :t)"),
        {"u": user_id, "c": _FUTURE, "t": "2026-12-01 10:00:00"},
    )
    db.execute(
        text("INSERT INTO user_notification_preferences (user_id, category, channel) VALUES (:u, :c, 'off')"),
        {"u": user_id, "c": _FUTURE},
    )
    db.commit()


def test_the_rows_load_with_the_unknown_value_as_written(make_user, db):
    user = make_user()
    db.add(Notification(user_id=user.id, category=NotificationCategory.login_alert, payload_json={}))
    db.commit()
    _rows_from_a_newer_release(db, user.id)
    db.expire_all()

    categories = sorted(str(getattr(n.category, "value", n.category)) for n in db.query(Notification))
    assert categories == [_FUTURE, "login_alert"]
    known = db.query(Notification).filter(Notification.category == NotificationCategory.login_alert).one()
    assert known.category is NotificationCategory.login_alert
    assert [p.category for p in db.query(UserNotificationPreference)] == [_FUTURE]


@pytest.mark.asyncio
async def test_the_preferences_page_still_opens(make_user, db, client, login_as):
    user = make_user(email="u@test.local", password=_PASSWORD)
    _rows_from_a_newer_release(db, user.id)
    token, _ = await login_as("u@test.local", _PASSWORD)

    resp = await client.get("/api/notifications/preferences", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200, resp.text


def test_a_backup_exported_after_the_rollback_still_imports(make_user, db):
    """The export skips what this build cannot name: the import validates every
    category and would refuse the whole file."""
    user = make_user(email="u@test.local", role=UserRole.admin)
    _rows_from_a_newer_release(db, user.id)

    raw = cb.build_backup(db, categories=["users", "logs"], secret_mode="exclude", passphrase=None, include_env=False)

    payload = json.loads(raw)["payload"]
    assert _FUTURE not in json.dumps(payload)
    cb.preview_backup(db, cb.parse_backup(raw, passphrase=None), actor=user)


@pytest.mark.asyncio
async def test_the_bell_lists_the_rows_it_can_name(make_user, db, client, login_as):
    """GET /api/notifications built every row into the response model, whose
    category cannot hold a value this build lacks: one such row made the whole
    bell answer 500 after a Rollback."""
    user = make_user(email="u@test.local", password=_PASSWORD)
    db.add(Notification(user_id=user.id, category=NotificationCategory.login_alert, payload_json={}))
    db.commit()
    _rows_from_a_newer_release(db, user.id)
    token, _ = await login_as("u@test.local", _PASSWORD)

    resp = await client.get("/api/notifications", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    # Every row but the one from the newer release (signing in adds its own
    # login_alert, so count what is stored rather than assume).
    stored = db.execute(text("SELECT COUNT(*) FROM notifications WHERE user_id = :u"), {"u": user.id}).scalar()
    assert _FUTURE not in [i["category"] for i in body["items"]]
    assert len(body["items"]) == body["total"] == stored - 1
    assert body["unread_count"] == stored - 1


def test_the_stream_replay_keeps_the_rows_it_can_name(make_user, db):
    """The SSE catch-up replay read `n.category.value` inside one try: a row of
    an unknown category dropped the WHOLE replay, known rows included."""
    from app.services import sse as sse_svc

    user = make_user(email="u@test.local")
    known = Notification(user_id=user.id, category=NotificationCategory.login_alert, payload_json={})
    db.add(known)
    db.commit()
    _rows_from_a_newer_release(db, user.id)

    frames = sse_svc._catchup_frames(user.id, 0)

    assert [fid for _f, fid in frames] == [known.id]
