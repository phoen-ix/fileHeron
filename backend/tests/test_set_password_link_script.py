"""`scripts/set_password_link.py` - for someone who cannot use "Forgot password".

An admin who forgot the password of a fresh install, before a mail server was
configured, had no way back in: `promote_user.py` re-grants the role,
`reset_2fa.py` clears a second factor, and neither sets a password. The script
hands over the link an admin's "Force password reset" hands over.

The link is USED here, through the real route, the way the person it is handed
to uses it. Executed like the docs invoke it (`runpy`, `run_name="__main__"`),
plus the subprocess-from-a-foreign-cwd test that alone can see the sys.path
shim (see `test_promote_user_script.py`)."""

from __future__ import annotations

import re
import runpy
import sys
from pathlib import Path

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.password_reset_token import PasswordResetToken

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "set_password_link.py"
OLD_PW = "LongCorrectHorse123!"
NEW_PW = "Apfelbaum-Laterne-2027"


def _run(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["set_password_link.py", *argv])
    try:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _audit(db) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.password_reset_requested.value).all()


def _token_rows(db, user_id: int) -> int:
    return db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user_id).count()


@pytest.mark.asyncio
async def test_the_printed_link_sets_a_password_once(monkeypatch, client, db, make_user, capsys):
    user = make_user(email="chefin@test.local", password=OLD_PW)

    assert _run(monkeypatch, "chefin@test.local") == 0

    out = capsys.readouterr().out
    link = re.search(r"^\s+(\S+/reset-password/(\S+))$", out, re.M)
    assert link, out
    assert "chefin@test.local" in out and "role=" in out and "valid until" in out and "one use" in out
    (row,) = _audit(db)
    assert row.actor_user_id is None and row.target_id == str(user.id)
    assert row.extra == {"forced_by_admin": False, "via": "host-cli"}
    assert link.group(2) not in str(row.extra), "the token is in no audit row"

    used = await client.post("/api/auth/reset-password", json={"token": link.group(2), "new_password": NEW_PW})
    assert used.status_code == 200, used.text
    old = await client.post("/api/auth/login", json={"email": "chefin@test.local", "password": OLD_PW})
    assert old.status_code == 401, old.text
    new = await client.post("/api/auth/login", json={"email": "chefin@test.local", "password": NEW_PW})
    assert new.status_code == 200 and new.json()["access_token"], new.text
    again = await client.post("/api/auth/reset-password", json={"token": link.group(2), "new_password": OLD_PW})
    assert (again.status_code, again.json()["code"]) == (410, "RESET_TOKEN_USED"), "a link works once"


def test_the_link_is_built_on_the_sites_address(monkeypatch, db, make_user, capsys):
    from app.services import site as site_svc

    make_user(email="a@test.local")
    monkeypatch.setattr(site_svc, "get_site_url", lambda _db: "https://dateien.example.at")
    assert _run(monkeypatch, "a@test.local") == 0
    assert "  https://dateien.example.at/reset-password/" in capsys.readouterr().out


def test_a_disabled_account_gets_the_link_and_is_told_it_will_not_sign_in(monkeypatch, db, make_user, capsys):
    user = make_user(email="gone@test.local")
    user.is_disabled = True
    db.commit()
    assert _run(monkeypatch, "gone@test.local") == 0
    out = capsys.readouterr().out
    assert "/reset-password/" in out and "this account is disabled" in out


def test_an_unknown_or_erased_account_is_refused(monkeypatch, db, make_user, capsys):
    assert _run(monkeypatch, "nobody@test.local") == 1
    tomb = make_user(email="erased-77@erased.invalid")
    assert _run(monkeypatch, "erased-77@erased.invalid") == 1
    db.expire_all()
    assert _token_rows(db, tomb.id) == 0 and _audit(db) == []
    assert "/reset-password/" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [(), ("a@test.local", "b@test.local"), ("--all",)])
def test_a_wrong_invocation_prints_usage(monkeypatch, db, argv):
    assert _run(monkeypatch, *argv) == 2


def test_the_module_invocation_works_too(monkeypatch, db, make_user):
    make_user(email="mod@test.local")
    monkeypatch.setattr(sys, "argv", ["set_password_link", "mod@test.local"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("scripts.set_password_link", run_name="__main__")
    assert exc.value.code == 0
    assert len(_audit(db)) == 1


def test_the_syspath_shim_survives_a_foreign_cwd():
    """`python scripts/<name>.py` puts scripts/ on sys.path and not the package
    root. Only a subprocess from another directory can see a missing shim: here
    `app` is already imported. With no argument the script prints usage and
    returns 2 after its imports."""
    import subprocess

    # S603: this interpreter and a path literal from this file.
    r = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        cwd="/",
        timeout=60,
    )
    combined = r.stdout + r.stderr
    assert "Traceback" not in combined, combined
    assert r.returncode == 2 and "usage:" in combined, combined
