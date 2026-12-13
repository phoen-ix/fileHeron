"""Manual CLI: clear a user's second factor (by email).

For someone who lost both the authenticator and the recovery codes: nothing else
can clear them (`promote_user.py` only re-grants admin). Removes the TOTP secret
and every recovery code, and - only with `--passkeys` - every passkey; ends all
of the user's sessions, as a password reset does. Where 2FA is required, the
user enrols again at their next sign-in.

Usage (from the container):
    docker compose exec backend python scripts/reset_2fa.py user@example.com [--passkeys]
"""

from __future__ import annotations

# `python scripts/<name>.py` puts scripts/ on sys.path but not the package root;
# see promote_user.py.
import sys as _sys
from pathlib import Path as _Path

_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))

import sys  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.models.audit_log import AuditEventType  # noqa: E402
from app.models.user_webauthn_credential import UserWebAuthnCredential  # noqa: E402
from app.services.audit import record_audit_event  # noqa: E402
from app.services.erasure import is_erased  # noqa: E402
from app.services.jwt_session import revoke_all_user_refresh_tokens  # noqa: E402
from app.services.user_lookup import user_by_email  # noqa: E402

USAGE = "usage: python scripts/reset_2fa.py <email> [--passkeys]"


def main(argv: list[str]) -> int:
    args = argv[1:]
    passkeys = "--passkeys" in args
    rest = [a for a in args if a != "--passkeys"]
    if len(rest) != 1 or rest[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 2

    email = rest[0].strip()
    db = SessionLocal()
    try:
        user = user_by_email(db, email)
        if user is None:
            print(f"no user found with email matching {email!r}", file=sys.stderr)
            return 1
        if is_erased(user):
            print(f"user id={user.id} is an erased account; nothing to reset", file=sys.stderr)
            return 1
        had_totp = user.totp is not None
        if had_totp:
            db.delete(user.totp)
        codes = list(user.recovery_codes)
        for rc in codes:
            db.delete(rc)
        removed = 0
        if passkeys:
            creds = db.query(UserWebAuthnCredential).filter(UserWebAuthnCredential.user_id == user.id).all()
            for cred in creds:
                db.delete(cred)
            removed = len(creds)
        sessions = revoke_all_user_refresh_tokens(db, user.id)
        record_audit_event(
            db,
            # No signed-in actor; `via: host-cli` names the channel, as in
            # promote_user.py and unblock_ip.py.
            event_type=AuditEventType.two_factor_reset,
            actor_user_id=None,
            target_type="user",
            target_id=user.id,
            metadata={
                "via": "host-cli",
                "reason": "manual_cli",
                "totp": had_totp,
                "recovery_codes": len(codes),
                "passkeys": removed if passkeys else None,
                "sessions_revoked": sessions,
            },
        )
        db.commit()
        print(
            f"reset 2FA for user id={user.id} email={user.email}: "
            f"TOTP {'removed' if had_totp else 'was not set up'}, {len(codes)} recovery code(s) removed, "
            + (f"{removed} passkey(s) removed" if passkeys else "passkeys kept (--passkeys removes them)")
            + f", {sessions} session(s) ended"
        )
    finally:
        db.close()
        # A clean close for the pooled connection (see create_admin.py): left to
        # process exit it is an "Aborted connection" warning in MariaDB's log.
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
