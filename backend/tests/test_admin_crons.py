"""Admin scheduled-tasks (cron) endpoints (v1.28.0)."""

from __future__ import annotations

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import Locale, UserRole
from app.services import settings as s

PW = "Pass12345678!"


async def _admin_token(make_user, login_as):
    make_user(email="admin@test.local", role=UserRole.admin, password=PW)
    return (await login_as("admin@test.local", PW))[0]


def _h(t):
    return {"Authorization": f"Bearer {t}"}


@pytest.mark.asyncio
async def test_list_crons(make_user, client, login_as):
    t = await _admin_token(make_user, login_as)
    r = await client.get("/api/admin/crons", headers=_h(t))
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["items"]) == len(__import__("app.services.cron_schedule", fromlist=["REGISTRY"]).REGISTRY)
    names = {i["name"] for i in body["items"]}
    assert "expire_files" in names and "imap_poll" in names
    assert "rescan_inbound_attachments" in names  # audit L18
    ef = next(i for i in body["items"] if i["name"] == "expire_files")
    assert ef["kind"] == "interval" and ef["interval_minutes"] == 60 and ef["enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "locale, title, sentence",
    [
        ("en", "End expired shares", "Ends shares past their expiry and deletes their files."),
        (
            "de",
            "Abgelaufene Freigaben beenden",
            "Beendet Freigaben, deren Ablaufzeit erreicht ist, und löscht ihre Dateien.",
        ),
    ],
)
async def test_a_task_is_named_and_described_in_the_admins_language(
    make_user, db, client, login_as, locale, title, sentence
):
    """The page showed every task by its code name with an English sentence,
    on an otherwise German page (promotion analysis F-021)."""
    admin = make_user(email="admin@test.local", role=UserRole.admin, password=PW)
    admin.locale = Locale(locale)
    db.commit()
    token = (await login_as("admin@test.local", PW))[0]
    items = (await client.get("/api/admin/crons", headers=_h(token))).json()["items"]
    row = next(i for i in items if i["name"] == "expire_files")
    assert (row["title"], row["description"]) == (title, sentence)
    # No row falls back to a phrase's key or to its code name.
    assert all(i["title"] and "." not in i["title"] and i["title"] != i["name"] for i in items)
    # A save answers with the same wording.
    saved = await client.put(
        "/api/admin/crons/expire_files",
        headers=_h(token),
        json={"enabled": True, "kind": "interval", "interval_minutes": 60, "daily_time": "02:00"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["title"] == title


@pytest.mark.asyncio
async def test_update_cron_persists_and_audits(make_user, db, client, login_as):
    t = await _admin_token(make_user, login_as)
    r = await client.put(
        "/api/admin/crons/expire_files",
        json={"enabled": True, "kind": "interval", "interval_minutes": 15, "daily_time": "02:00"},
        headers=_h(t),
    )
    assert r.status_code == 200, r.text
    assert r.json()["interval_minutes"] == 15
    assert s.get(db, "cron.expire_files.interval_minutes") == "15"
    audit = db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.cron_schedule_changed).one()
    assert audit.target_id == "expire_files"


@pytest.mark.asyncio
async def test_update_cron_disable(make_user, db, client, login_as):
    t = await _admin_token(make_user, login_as)
    r = await client.put(
        "/api/admin/crons/prune_history",
        json={"enabled": False, "kind": "daily", "interval_minutes": 1440, "daily_time": "03:30"},
        headers=_h(t),
    )
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False and r.json()["daily_time"] == "03:30"


@pytest.mark.asyncio
async def test_update_rejects_unknown_and_bad_time(make_user, client, login_as):
    t = await _admin_token(make_user, login_as)
    assert (
        await client.put(
            "/api/admin/crons/nope",
            json={"enabled": True, "kind": "interval", "interval_minutes": 60, "daily_time": "02:00"},
            headers=_h(t),
        )
    ).status_code == 404
    bad = await client.put(
        "/api/admin/crons/expire_files",
        json={"enabled": True, "kind": "daily", "interval_minutes": 60, "daily_time": "25:99"},
        headers=_h(t),
    )
    assert bad.status_code == 422  # pattern validation


@pytest.mark.asyncio
async def test_non_admin_forbidden(make_user, client, login_as):
    make_user(email="emp@test.local", role=UserRole.employee, password=PW)
    t = (await login_as("emp@test.local", PW))[0]
    assert (await client.get("/api/admin/crons", headers=_h(t))).status_code in (401, 403)


@pytest.mark.asyncio
async def test_on_testing_the_page_edits_the_admins_own_release_check_schedule(make_user, db, client, login_as):
    """On the testing channel the release check runs at least hourly (audit
    B7-16). The page listed that CAPPED schedule in its form, so saving the row
    as shown - say, to turn its failure alert on - stored the cap as the admin's
    own schedule, and it outlived a switch back to stable. The form now carries
    what the admin stored; the hourly cadence is a note beside it."""
    from datetime import datetime, timedelta

    t = await _admin_token(make_user, login_as)
    s.set_value(db, key="cron.release_check.kind", value="daily", actor=None)
    s.set_value(db, key="cron.release_check.daily_time", value="04:00", actor=None)
    s.set_value(db, key=s.Keys.UPDATES_CHANNEL, value="testing", actor=None)
    db.commit()

    r = await client.get("/api/admin/crons", headers=_h(t))
    row = next(i for i in r.json()["items"] if i["name"] == "release_check")
    assert (row["kind"], row["daily_time"], row["runs_every_minutes"]) == ("daily", "04:00", 60)
    nxt = datetime.fromisoformat(row["next_run_at"])
    assert nxt - datetime.now(nxt.tzinfo) <= timedelta(minutes=60), "Next run follows what actually runs"
    others = [i["runs_every_minutes"] for i in r.json()["items"] if i["name"] != "release_check"]
    assert others == [None] * len(others)

    row["alert_on_failure"] = True
    put = await client.put(
        "/api/admin/crons/release_check",
        json={k: row[k] for k in ("enabled", "kind", "interval_minutes", "daily_time", "alert_on_failure")},
        headers=_h(t),
    )
    assert put.status_code == 200, put.text
    db.expire_all()
    assert (s.get(db, "cron.release_check.kind"), s.get(db, "cron.release_check.daily_time")) == ("daily", "04:00")

    s.set_value(db, key=s.Keys.UPDATES_CHANNEL, value="stable", actor=None)
    db.commit()
    r = await client.get("/api/admin/crons", headers=_h(t))
    row = next(i for i in r.json()["items"] if i["name"] == "release_check")
    assert (row["kind"], row["runs_every_minutes"]) == ("daily", None)
