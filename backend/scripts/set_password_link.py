"""Manual CLI: print a one-time set-password link for a user (by email).

For someone who cannot use "Forgot password": no mail server is configured yet,
or mail does not reach them. An admin locked out of a fresh install had no way
back in - `promote_user.py` re-grants the role and `reset_2fa.py` clears a
second factor, and neither sets a password. The link is the one an admin's
"Force password reset" hands over: valid for an hour, spent on first use, and
setting the password through it ends the user's sessions.

It clears no second factor (`reset_2fa.py`) and enables no disabled account.

Usage (from the container):
    docker compose exec backend python scripts/set_password_link.py user@example.com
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
from app.services import email as email_svc  # noqa: E402
from app.services import site as site_svc  # noqa: E402
from app.services.erasure import is_erased  # noqa: E402
from app.services.user_lookup import user_by_email  # noqa: E402
from app.services.user_management import force_password_reset  # noqa: E402

USAGE = "usage: python scripts/set_password_link.py <email>"


def main(argv: list[str]) -> int:
    args = argv[1:]
    if len(args) != 1 or args[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 2

    email = args[0].strip()
    db = SessionLocal()
    try:
        user = user_by_email(db, email)
        if user is None:
            print(f"no user found with email matching {email!r}", file=sys.stderr)
            return 1
        if is_erased(user):
            print(f"user id={user.id} is an erased account; it cannot sign in", file=sys.stderr)
            return 1
        # actor=None: the audit row (password_reset_requested) carries no
        # account and `via: host-cli`.
        forced = force_password_reset(db, actor=None, target=user, forced_by_admin=False)
        url = email_svc.password_reset_url(site_svc.get_site_url(db), forced.token)
        db.commit()
        print(f"set-password link for user id={user.id} email={user.email} role={user.role.value}:")
        print(f"  {url}")
        print(f"valid until {forced.expires_at:%Y-%m-%d %H:%M} UTC, for one use. Hand it over as you would a password.")
        if user.is_disabled:
            print("NOTE: this account is disabled: a new password does not let it sign in.")
    finally:
        db.close()
        # A clean close for the pooled connection (see create_admin.py): left to
        # process exit it is an "Aborted connection" warning in MariaDB's log.
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
