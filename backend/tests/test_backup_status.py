"""The `backup` block of the admin's status page (`services/backup_status.py`).

A fresh install had no backup and nothing said so, and the one file no backup
holds (`.env`) was mentioned only on the encryption switch. The page now shows
when `scripts/backup.sh` last ran - from the record that script leaves in the
updater's state directory, read as untrusted input - and whether an admin has
confirmed that a copy of `.env` is kept elsewhere.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.user import UserRole
from app.services import backup_status, config_backup, release_apply
from app.services import settings as settings_svc
from app.utils.timeutil import utc_now


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(release_apply, "STATE_DIR", tmp_path)
    return tmp_path


def _record(state, *, age: timedelta = timedelta(hours=3), **over) -> dict:
    data = {
        "finished_at": (utc_now() - age).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "name": "2026-12-27_030412",
        "offsite": None,
    } | over
    (state / backup_status.LAST_BACKUP_FILE).write_text(json.dumps(data))
    return data


PW = "LongCorrectHorse123!"


async def _headers(login_as, make_user, role: UserRole) -> dict[str, str]:
    make_user(email=f"{role.value}@test.local", password=PW, role=role)
    token, _ = await login_as(f"{role.value}@test.local", PW)
    return {"Authorization": f"Bearer {token}"}


async def _status(client, login_as, make_user):
    headers = await _headers(login_as, make_user, UserRole.admin)
    r = await client.get("/api/admin/system/status", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["backup"], headers


@pytest.mark.asyncio
async def test_an_install_that_never_ran_a_backup_says_so(client, login_as, make_user, state):
    backup, _ = await _status(client, login_as, make_user)
    assert backup == {"last": None, "stale": True, "env_copy_confirmed_at": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("age", "offsite", "stale"),
    [(timedelta(hours=3), None, False), (timedelta(hours=47), True, False), (timedelta(hours=49), False, True)],
)
async def test_the_last_run_is_shown_and_two_days_is_stale(client, login_as, make_user, state, age, offsite, stale):
    written = _record(state, age=age, offsite=offsite)
    backup, _ = await _status(client, login_as, make_user)
    assert backup["last"] == {
        "finished_at": written["finished_at"].rstrip("Z"),
        "name": written["name"],
        "offsite": offsite,
    }
    assert backup["stale"] is stale


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        json.dumps({"finished_at": "yesterday", "name": "x", "offsite": None}),
        json.dumps({"finished_at": "2026-12-27T03:00:00Z", "name": 7, "offsite": None}),
        json.dumps({"finished_at": "2026-12-27T03:00:00Z", "name": "x" * 65, "offsite": None}),
        json.dumps({"finished_at": "2026-12-27T03:00:00Z", "name": "x", "offsite": "yes"}),
        json.dumps({"finished_at": "2026-12-27T03:00:00Z", "name": "x", "pad": "p" * 5000}),
    ],
)
def test_a_record_that_is_not_what_the_script_writes_is_no_record(state, content):
    """The file is written from outside the app: nothing in it raises, and
    nothing in it is passed on unless it has the three fields' shapes."""
    (state / backup_status.LAST_BACKUP_FILE).write_text(content)
    assert backup_status.read_last_backup() is None


def test_a_link_or_a_directory_in_the_records_place_is_not_followed(state, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"finished_at": "2026-12-27T03:00:00Z", "name": "x", "offsite": None}))
    record = state / backup_status.LAST_BACKUP_FILE
    record.symlink_to(target)
    assert backup_status.read_last_backup() is None
    record.unlink()
    record.mkdir()
    assert backup_status.read_last_backup() is None


def test_what_the_backup_script_writes_is_read(state):
    """The script's own printf, run under sh, against the reader."""
    import re
    import shutil
    import subprocess
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "scripts" / "backup.sh").read_text(encoding="utf-8")
    fmt = re.search(r"printf '(\{\"finished_at\".*?)' ", src)
    assert fmt, "backup.sh no longer writes the record with this printf"
    sh = shutil.which("sh")
    assert sh
    # S603: sh running one printf taken from this repo's script.
    out = subprocess.run(  # noqa: S603
        [sh, "-c", f"printf '{fmt.group(1)}' 2026-12-27T03:04:12Z 2026-12-27_030412 true"],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout
    (state / backup_status.LAST_BACKUP_FILE).write_text(out)
    read = backup_status.read_last_backup()
    assert read is not None and read["name"] == "2026-12-27_030412" and read["offsite"] is True
    assert read["finished_at"].isoformat() == "2026-12-27T03:04:12"


@pytest.mark.asyncio
async def test_an_admin_confirms_the_env_copy_and_can_take_it_back(client, login_as, make_user, db, state):
    backup, headers = await _status(client, login_as, make_user)
    assert backup["env_copy_confirmed_at"] is None

    r = await client.put("/api/admin/system/env-copy-confirmed", json={"confirmed": True}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["env_copy_confirmed_at"] is not None
    again = await client.get("/api/admin/system/status", headers=headers)
    assert again.json()["backup"]["env_copy_confirmed_at"] == r.json()["env_copy_confirmed_at"]

    r = await client.put("/api/admin/system/env-copy-confirmed", json={"confirmed": False}, headers=headers)
    assert r.status_code == 200 and r.json()["env_copy_confirmed_at"] is None
    db.expire_all()
    assert settings_svc.get(db, settings_svc.Keys.OPS_ENV_COPY_CONFIRMED_AT) is None

    rows = (
        db.query(AuditLog)
        .filter(AuditLog.event_type == AuditEventType.settings_changed.value, AuditLog.target_id == "backup_copy")
        .order_by(AuditLog.id)
        .all()
    )
    assert [(row.target_type, row.extra) for row in rows] == [
        ("settings", {"confirmed": True}),
        ("settings", {"confirmed": False}),
    ]
    assert all(row.actor_user_id is not None for row in rows)


@pytest.mark.asyncio
async def test_only_an_admin_confirms(client, login_as, make_user, state):
    headers = await _headers(login_as, make_user, UserRole.employee)
    r = await client.put("/api/admin/system/env-copy-confirmed", json={"confirmed": True}, headers=headers)
    assert r.status_code == 403, r.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environment", "host", "sends"),
    [("production", "", False), ("production", "smtp.example.org", True), ("development", "", True)],
)
async def test_the_status_says_whether_mail_leaves(
    client, login_as, make_user, state, monkeypatch, environment, host, sends
):
    """False only in production with no mail server: the Overview then says
    first thing that nothing the app mails is sent (F-025)."""
    from app.config import settings
    from app.services import email as email_svc
    from app.utils.emailing import SmtpConfig

    cfg = SmtpConfig(host=host, port=587, user="", password="", from_email="f@example.org", from_name="F")
    _, headers = await _status(client, login_as, make_user)
    monkeypatch.setattr(settings, "ENVIRONMENT", environment)
    monkeypatch.setattr(email_svc, "resolve_smtp_config", lambda _db: cfg)
    r = await client.get("/api/admin/system/status", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["sends_mail"] is sends


def test_another_instances_confirmation_does_not_travel_in_a_config_backup():
    assert config_backup._is_transient(settings_svc.Keys.OPS_ENV_COPY_CONFIRMED_AT)
