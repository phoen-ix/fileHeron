"""`scripts/reset_2fa.py` - for someone who lost both the authenticator and the
recovery codes. Nothing else cleared a second factor: `promote_user.py` only
re-grants admin, and there is no admin route.

Executed the way the docs invoke it (`runpy`, `run_name="__main__"`), plus the
subprocess-from-a-foreign-cwd test that alone can see the sys.path shim (see
`test_promote_user_script.py`)."""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

import pytest

from app.models.audit_log import AuditEventType, AuditLog
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.models.user_recovery_code import UserRecoveryCode
from app.models.user_totp import UserTOTP
from app.models.user_webauthn_credential import UserWebAuthnCredential
from tests.test_login_flow_2fa_e2e import _enable_2fa

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reset_2fa.py"
PW = "LongCorrectHorse123!"


def _run(monkeypatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["reset_2fa.py", *argv])
    try:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def _passkey(db, user_id: int) -> None:
    db.add(UserWebAuthnCredential(user_id=user_id, credential_id=b"cred", public_key=b"pk", name="key"))
    db.commit()


def _rows(db, model, user_id: int) -> int:
    return db.query(model).filter(model.user_id == user_id).count()


def _live_sessions(db, user_id: int) -> int:
    return db.query(RefreshToken).filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)).count()


def _audit(db) -> list[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.event_type == AuditEventType.two_factor_reset.value).all()


@pytest.mark.asyncio
async def test_it_clears_the_second_factor_ends_sessions_and_the_password_signs_in(
    monkeypatch, client, db, make_user, capsys
):
    user = make_user(email="lost@test.local", password=PW)
    await _enable_2fa(client, "lost@test.local", PW)  # signs in: a live session
    before = await client.post("/api/auth/login", json={"email": "lost@test.local", "password": PW})
    assert before.json()["code"] == "TOTP_REQUIRED"
    assert _live_sessions(db, user.id) >= 1

    assert _run(monkeypatch, "lost@test.local") == 0

    db.expire_all()
    assert _rows(db, UserTOTP, user.id) == 0
    assert _rows(db, UserRecoveryCode, user.id) == 0
    # Ended the way a password reset ends them: refresh rows revoked, and the
    # high-water mark that refuses access tokens minted before it.
    assert _live_sessions(db, user.id) == 0
    assert db.get(User, user.id).sessions_invalidated_at is not None
    after = await client.post("/api/auth/login", json={"email": "lost@test.local", "password": PW})
    assert after.status_code == 200, after.text
    assert after.json()["access_token"]
    (row,) = _audit(db)
    assert row.actor_user_id is None and row.target_id == str(user.id)
    assert row.extra["via"] == "host-cli"
    assert row.extra["totp"] is True and row.extra["recovery_codes"] == 10
    assert row.extra["passkeys"] is None and row.extra["sessions_revoked"] >= 1
    out = capsys.readouterr().out
    assert f"user id={user.id}" in out and "TOTP removed" in out and "10 recovery code(s) removed" in out


def test_passkeys_stay_unless_asked(monkeypatch, db, make_user, capsys):
    user = make_user(email="keys@test.local")
    _passkey(db, user.id)

    assert _run(monkeypatch, "keys@test.local") == 0
    db.expire_all()
    assert _rows(db, UserWebAuthnCredential, user.id) == 1
    assert "passkeys kept" in capsys.readouterr().out

    assert _run(monkeypatch, "--passkeys", "keys@test.local") == 0
    db.expire_all()
    assert _rows(db, UserWebAuthnCredential, user.id) == 0
    assert "1 passkey(s) removed" in capsys.readouterr().out
    assert [r.extra["passkeys"] for r in _audit(db)] == [None, 1]


def test_an_unknown_or_erased_account_is_refused(monkeypatch, db, make_user):
    assert _run(monkeypatch, "nobody@test.local") == 1
    tomb = make_user(email="erased-77@erased.invalid")
    _passkey(db, tomb.id)
    assert _run(monkeypatch, "--passkeys", "erased-77@erased.invalid") == 1
    db.expire_all()
    assert _rows(db, UserWebAuthnCredential, tomb.id) == 1
    assert _audit(db) == []


@pytest.mark.parametrize("argv", [(), ("a@test.local", "b@test.local"), ("--totp",)])
def test_a_wrong_invocation_prints_usage(monkeypatch, db, argv):
    assert _run(monkeypatch, *argv) == 2


def test_the_module_invocation_works_too(monkeypatch, db, make_user):
    make_user(email="mod@test.local")
    monkeypatch.setattr(sys, "argv", ["reset_2fa", "mod@test.local"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("scripts.reset_2fa", run_name="__main__")
    assert exc.value.code == 0
    assert len(_audit(db)) == 1


def test_the_syspath_shim_survives_a_foreign_cwd():
    import subprocess

    # S603: this interpreter and a path literal from this file; no shell.
    r = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, cwd="/", timeout=60
    )
    combined = r.stdout + r.stderr
    assert "Traceback" not in combined, combined
    assert r.returncode == 2 and "usage:" in combined
