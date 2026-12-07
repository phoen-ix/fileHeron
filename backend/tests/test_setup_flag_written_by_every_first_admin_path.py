"""Every path that makes the first admin closes the setup wizard for good.

`setup.completed_at` is the sticky flag that keeps anonymous POST /api/setup/admin
shut once an instance has an admin, whatever later happens to its admins - but
only the wizard wrote it. An instance whose first admin came from
ADMIN_BOOTSTRAP_EMAIL (Path 1 creating, Path 2 promoting), from promote_user.py,
or from before the flag existed kept the reversible "an enabled admin exists"
fallback: lose the last enabled admin (a botched restore, a hand edit, a guard
bug) and the first visitor could create an admin on a live instance.

A config import must keep the flag too: it is this instance's history, so a
backup neither carries it elsewhere nor wipes it here (B1-07).
"""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest

from app.models.user import User, UserRole
from app.services import config_backup as cb
from app.services import settings as settings_svc
from app.services import setup as setup_svc
from app.services.admin_bootstrap import bootstrap_admin_if_configured
from tests.test_config_backup import _admin, _fresh_session

FLAG = settings_svc.Keys.SETUP_COMPLETED_AT


@pytest.fixture
def bootstrap_env(monkeypatch):
    from app.config import settings

    def _set(email: str = "", password: str = "") -> None:
        monkeypatch.setattr(settings, "ADMIN_BOOTSTRAP_EMAIL", email)
        monkeypatch.setattr(settings, "ADMIN_BOOTSTRAP_PASSWORD", password)

    return _set


def _lose_every_admin(db) -> None:
    for admin in db.query(User).filter(User.role == UserRole.admin).all():
        admin.is_disabled = True
    db.commit()


def test_path_one_writes_the_flag(db, bootstrap_env):
    bootstrap_env("boot@test.local", "BootstrapPass123!")
    bootstrap_admin_if_configured(db)

    assert settings_svc.get(db, FLAG) is not None
    _lose_every_admin(db)
    assert setup_svc.is_setup_complete(db) is True


def test_path_two_writes_the_flag(db, make_user, bootstrap_env):
    make_user(email="boot@test.local", role=UserRole.client)
    bootstrap_env("boot@test.local")
    bootstrap_admin_if_configured(db)

    db.expire_all()
    assert db.query(User).filter(User.email == "boot@test.local").one().role == UserRole.admin
    assert settings_svc.get(db, FLAG) is not None


def test_an_admin_without_the_flag_gets_it_at_startup(db, make_user, bootstrap_env):
    """An instance set up before the flag existed - or by Path 1 before it wrote
    one. Startup runs the bootstrap whether or not ADMIN_BOOTSTRAP_EMAIL is set."""
    make_user(email="boss@test.local", role=UserRole.admin)
    assert settings_svc.get(db, FLAG) is None
    bootstrap_env()
    bootstrap_admin_if_configured(db)

    assert settings_svc.get(db, FLAG) is not None
    _lose_every_admin(db)
    assert setup_svc.is_setup_complete(db) is True


def test_a_disabled_admin_is_evidence_enough(db, make_user, bootstrap_env):
    """An admin row of any state means setup happened; the way back for a lost
    admin is promote_user.py on the host, never the anonymous wizard."""
    make_user(email="boss@test.local", role=UserRole.admin, is_disabled=True)
    bootstrap_env()
    bootstrap_admin_if_configured(db)

    assert setup_svc.is_setup_complete(db) is True


def test_control_an_instance_with_no_admin_keeps_its_wizard(db, make_user, bootstrap_env):
    make_user(email="client@test.local", role=UserRole.client)
    bootstrap_env()
    bootstrap_admin_if_configured(db)

    assert settings_svc.get(db, FLAG) is None
    assert setup_svc.is_setup_complete(db) is False


def test_promote_user_writes_the_flag(db, make_user, monkeypatch):
    """Executed as documented, not imported: importing `scripts.promote_user`
    would make test_promote_user_script.py's `runpy.run_module` warn."""
    make_user(email="first@test.local", role=UserRole.employee)
    monkeypatch.setattr(sys, "argv", ["promote_user.py", "first@test.local"])
    with pytest.raises(SystemExit) as done:
        runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "promote_user.py"), run_name="__main__")
    assert done.value.code == 0

    db.expire_all()
    assert settings_svc.get(db, FLAG) is not None
    _lose_every_admin(db)
    assert setup_svc.is_setup_complete(db) is True


@pytest.mark.asyncio
async def test_the_wizard_stays_shut_after_a_bootstrapped_instance_loses_its_admins(client, db, bootstrap_env):
    bootstrap_env("boot@test.local", "BootstrapPass123!")
    bootstrap_admin_if_configured(db)
    _lose_every_admin(db)

    r = await client.post(
        "/api/setup/admin",
        json={"email": "intruder@test.local", "password": "IntruderPass123!", "display_name": "Intruder"},
    )
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "SETUP_ALREADY_COMPLETE"
    assert db.query(User).filter(User.email == "intruder@test.local").count() == 0


def _settings_backup(src) -> dict:
    raw = cb.build_backup(
        src, categories=["settings_branding"], secret_mode="exclude", passphrase=None, include_env=False
    )
    return json.loads(raw.decode("utf-8"))


def test_a_config_backup_does_not_carry_the_flag():
    """The flag is this instance's history, not portable configuration."""
    src = _fresh_session()
    _admin(src)
    settings_svc.set_value(src, key=FLAG, value="2026-01-01T00:00:00", actor=None)
    src.commit()

    rows = _settings_backup(src)["payload"]["settings_branding"]["app_settings"]
    assert FLAG not in {row["key"] for row in rows}


@pytest.mark.parametrize("backup_flag", [None, "2020-01-01T00:00:00"], ids=["backup-without-it", "backup-carrying-one"])
def test_a_config_import_keeps_the_instances_own_flag(backup_flag):
    """A settings import wipes app_settings and reloads the backup's rows. The
    flag was an ordinary row, so a backup without it (taken where setup predates
    the flag, or hand-edited) deleted the live one and reopened the reversible
    "an enabled admin exists" fallback until the next startup backfill (B1-07);
    a backup carrying one replaced this instance's value with another's."""
    src = _fresh_session()
    _admin(src)
    doc = _settings_backup(src)
    if backup_flag is not None:
        doc["payload"]["settings_branding"]["app_settings"].append(
            {"key": FLAG, "value": backup_flag, "is_encrypted": False}
        )

    tgt = _fresh_session()
    actor = _admin(tgt)
    settings_svc.set_value(tgt, key=FLAG, value="2026-02-02T00:00:00", actor=None)
    tgt.commit()
    parsed = cb.parse_backup(json.dumps(doc).encode("utf-8"), passphrase=None)
    cb.apply_backup(tgt, parsed=parsed, actor=actor, request=None)
    tgt.commit()

    assert settings_svc.get(tgt, FLAG) == "2026-02-02T00:00:00"
    _lose_every_admin(tgt)
    assert setup_svc.is_setup_complete(tgt) is True
