#!/usr/bin/env python3
"""Re-encrypt every Fernet-protected field under a new JWT_SECRET.

JWT_SECRET is the seed for the HKDF-derived Fernet key that protects:

- ``user_totp.secret_encrypted``      (per-user TOTP shared secrets)
- ``oidc_providers.client_secret_encrypted``  (per-provider IdP secrets)
- ``public_links.token_encrypted``    (public-link plaintext copy)
- ``app_settings`` rows where ``is_encrypted=True``  (today: SMTP_PASSWORD)
- ``webhooks.secret_encrypted``       (per-webhook HMAC signing secrets)
- ``secrets.key_encrypted``           (each secret's wrapped content key)
- ``secret_recipients.token_encrypted``  (secret links, re-viewable by the sender)
- ``secret_request_targets.token_encrypted``  (secret request links, for the requester)
- ``files.key_encrypted`` / ``inbound_attachments.key_encrypted``  (the data key of
  each file encrypted at rest - re-wrapped only; the file's bytes are untouched)

If you rotate JWT_SECRET without this script, all of the above become
unreadable - TOTP-enrolled users lock out, OIDC SSO breaks, the SMTP
password disappears, admins can't re-view public-link URLs, every
webhook delivery fails to sign, every unread secret is lost, and every
file encrypted at rest becomes unreadable.

``secrets.key_encrypted`` is re-wrapped at its OUTER layer only. A secret
sent with a passphrase has a second layer underneath, keyed by that
passphrase, which this script neither needs nor touches - the bytes inside
the outer layer are carried over as they are. The content (``ciphertext``)
is under the secret's own key and is not touched at all.

``tests/test_secret_lifecycle.py::test_the_rotation_script_rotates_every_encrypted_column``
fails when a model gains a ``*_encrypted`` column that this script does not
rotate.

Every user is signed out, in the same transaction: each live refresh token
is revoked and ``users.sessions_invalidated_at`` stamped. A new secret alone
ends only the access JWTs - a refresh token is matched by its plain SHA-256,
so every browser would have refreshed straight back in, a stolen cookie
included, while this text promised a forced re-login. API tokens are NOT
touched: they are unkeyed hashes as well and keep working; revoke them on the
admin API-tokens page if they may have leaked too.

USAGE
-----
1. Plan a maintenance window. Every user will have to sign in again.
2. Generate ``NEW_JWT_SECRET`` (>=32 chars, e.g.
   ``openssl rand -base64 48 | tr -d '=+/' | cut -c1-48``).
3. Pause the worker (cron jobs may write encrypted rows; this script
   does NOT take a row-level lock):
       docker compose stop worker
4. Run this script with BOTH the current and the next secret set in
   the environment, against a fresh DB session:
       OLD_JWT_SECRET="..." NEW_JWT_SECRET="..." \\
           docker compose exec -T backend python /app/scripts/rotate_jwt_secret.py
   Use ``--dry-run`` to count rows without writing.
5. Update ``.env`` so ``JWT_SECRET=$NEW_JWT_SECRET``.
6. Restart:
       docker compose restart backend worker
   Every session has ended; users sign in again; TOTP / OIDC / public-link
   re-view all continue to work because the on-disk ciphertext is
   already re-keyed. API tokens keep working (see above).

ROLLBACK
--------
If the script aborts mid-table, re-run with the SAME OLD/NEW pair -
already-re-encrypted rows will fail to decrypt with the OLD key and
are skipped automatically (logged as "already-rotated"). Run again
until "rotated=0 skipped=N already-rotated".

SAFETY
------
- The WHOLE rotation is one transaction: every table is rewritten and a
  single commit lands at the end (or a single rollback on error). The
  text here used to claim a transaction per table, which would have
  meant something quite different to an operator deciding whether it is
  safe to interrupt (audit 2026-07-30).
- Nothing is left half-encrypted either way: a row is either OLD-key or
  NEW-key, so an aborted run re-runs cleanly against the same pair.
- ``--dry-run`` performs all the decrypt+re-encrypt work in memory but
  rolls back. Verify the row counts before committing.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
from dataclasses import dataclass
from pathlib import Path

# This script moved from repo-root scripts/ to backend/scripts/ so that the
# backend image actually contains it: the Dockerfile copies `backend/scripts`,
# and its own documented invocation is
# `docker compose exec backend python /app/scripts/rotate_jwt_secret.py` - which
# could never have worked from the old location (audit 2026-07-30).
#
# Resolve for both layouts: backend/ in the repo, flattened under /app in the
# image. Same heuristic as scripts/restore_validate.py.
_HERE = Path(__file__).resolve().parent
_ROOT = next(
    (c for c in (_HERE.parent, _HERE.parent / "backend") if (c / "app").is_dir()),
    _HERE.parent,
)
sys.path.insert(0, str(_ROOT))

from cryptography.fernet import Fernet, InvalidToken  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402
from sqlalchemy import update  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.models.app_setting import AppSetting  # noqa: E402
from app.models.file import File  # noqa: E402
from app.models.inbound_attachment import InboundAttachment  # noqa: E402
from app.models.oidc_provider import OIDCProvider  # noqa: E402
from app.models.public_link import PublicLink  # noqa: E402
from app.models.refresh_token import RefreshToken  # noqa: E402
from app.models.secret import Secret, SecretRecipient  # noqa: E402
from app.models.secret_request import SecretRequestTarget  # noqa: E402
from app.models.user import User  # noqa: E402
from app.models.user_totp import UserTOTP  # noqa: E402
from app.models.webhook import Webhook  # noqa: E402
from app.utils.crypto import _FERNET_HKDF_INFO  # noqa: E402
from app.utils.dbresult import updated_rows  # noqa: E402
from app.utils.timeutil import utc_now  # noqa: E402


@dataclass
class RotationStats:
    rotated: int = 0
    already_rotated: int = 0
    null_or_empty: int = 0
    errors: int = 0


def _build_fernet(jwt_secret: str) -> Fernet:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_FERNET_HKDF_INFO,
    )
    derived = hkdf.derive(jwt_secret.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(derived))


def _rotate_bytes(old: Fernet, new: Fernet, value: bytes | None) -> tuple[bytes | None, str]:
    """Returns (new_value, status). status ∈ rotated|already|empty|error."""
    if value is None or len(value) == 0:
        return value, "empty"
    try:
        plaintext = old.decrypt(value)
    except InvalidToken:
        try:
            new.decrypt(value)
            return value, "already"
        except InvalidToken:
            return value, "error"
    return new.encrypt(plaintext), "rotated"


def _rotate_str(old: Fernet, new: Fernet, value: str | None) -> tuple[str | None, str]:
    if value is None or value == "":
        return value, "empty"
    raw, status = _rotate_bytes(old, new, value.encode("ascii"))
    if status == "rotated" and raw is not None:
        return raw.decode("ascii"), status
    return value, status


def _record(stats: RotationStats, status: str) -> None:
    if status == "rotated":
        stats.rotated += 1
    elif status == "already":
        stats.already_rotated += 1
    elif status == "empty":
        stats.null_or_empty += 1
    else:
        stats.errors += 1


def rotate_table(label: str, rows, get_field, set_field, is_bytes: bool, old: Fernet, new: Fernet) -> RotationStats:
    stats = RotationStats()
    for row in rows:
        v = get_field(row)
        new_v: bytes | str | None
        if is_bytes:
            new_v, status = _rotate_bytes(old, new, v)
        else:
            new_v, status = _rotate_str(old, new, v)
        if status == "rotated":
            set_field(row, new_v)
        _record(stats, status)
    print(
        f"  {label}: rotated={stats.rotated} already_rotated={stats.already_rotated} "
        f"empty={stats.null_or_empty} errors={stats.errors}"
    )
    return stats


def end_every_session(db) -> int:
    """Revoke every live refresh token and stamp every user's
    `sessions_invalidated_at` - `jwt_session.revoke_all_user_refresh_tokens`
    for the whole table. Returns the number of sessions ended."""
    now = utc_now()
    ended = updated_rows(
        db.execute(update(RefreshToken).where(RefreshToken.revoked_at.is_(None)).values(revoked_at=now))
    )
    db.execute(update(User).values(sessions_invalidated_at=now))
    print(f"  refresh_tokens: ended={ended} (every user signs in again; API tokens are not touched)")
    return ended


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Decrypt+re-encrypt in memory but roll back the transaction.",
    )
    args = parser.parse_args()

    old = os.environ.get("OLD_JWT_SECRET", "").strip()
    new = os.environ.get("NEW_JWT_SECRET", "").strip()
    if not old or not new:
        print("FATAL: both OLD_JWT_SECRET and NEW_JWT_SECRET must be set", file=sys.stderr)
        return 2
    if old == new:
        print("FATAL: OLD_JWT_SECRET == NEW_JWT_SECRET (nothing to do)", file=sys.stderr)
        return 2

    old_f = _build_fernet(old)
    new_f = _build_fernet(new)

    print(f"[rotate] mode: {'DRY-RUN' if args.dry_run else 'WRITE'}")
    print("[rotate] re-encrypting Fernet-protected fields:")

    db = SessionLocal()
    total_errors = 0
    try:
        # 1. TOTP secrets (bytes column).
        s = rotate_table(
            "user_totp.secret_encrypted",
            db.query(UserTOTP).all(),
            lambda r: r.secret_encrypted,
            lambda r, v: setattr(r, "secret_encrypted", v),
            is_bytes=True,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 2. OIDC client secrets (str column).
        s = rotate_table(
            "oidc_providers.client_secret_encrypted",
            db.query(OIDCProvider).all(),
            lambda r: r.client_secret_encrypted,
            lambda r, v: setattr(r, "client_secret_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 3. Public-link token_encrypted (str column, NULL for legacy rows).
        s = rotate_table(
            "public_links.token_encrypted",
            db.query(PublicLink).all(),
            lambda r: r.token_encrypted,
            lambda r, v: setattr(r, "token_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 4. app_settings (only rows with is_encrypted=True).
        s = rotate_table(
            "app_settings (encrypted rows)",
            db.query(AppSetting).filter(AppSetting.is_encrypted.is_(True)).all(),
            lambda r: r.value,
            lambda r, v: setattr(r, "value", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 5. Webhook signing secrets (str column). Missing this stranded every
        # webhook's HMAC secret after a rotation -> all deliveries failed to sign.
        s = rotate_table(
            "webhooks.secret_encrypted",
            db.query(Webhook).all(),
            lambda r: r.secret_encrypted,
            lambda r, v: setattr(r, "secret_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 6. Secrets: the wrapped content key (str column, NULL once a secret
        # has ended - shredded). Outer layer only; see the module docstring.
        s = rotate_table(
            "secrets.key_encrypted",
            db.query(Secret).all(),
            lambda r: r.key_encrypted,
            lambda r, v: setattr(r, "key_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 7. Secret links, kept so the sender can copy them again (str column,
        # NULL for account recipients and once a secret has ended).
        s = rotate_table(
            "secret_recipients.token_encrypted",
            db.query(SecretRecipient).all(),
            lambda r: r.token_encrypted,
            lambda r, v: setattr(r, "token_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 8. Secret request links, kept so the requester can copy them again
        # (str column, NULL for account targets and once a request has closed).
        s = rotate_table(
            "secret_request_targets.token_encrypted",
            db.query(SecretRequestTarget).all(),
            lambda r: r.token_encrypted,
            lambda r, v: setattr(r, "token_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        # 9-10. Data keys of files encrypted at rest (str column, NULL for every
        # plaintext file). Re-wrapping is all rotation needs: the key inside is
        # unchanged, so no file byte is rewritten.
        s = rotate_table(
            "files.key_encrypted",
            db.query(File).filter(File.key_encrypted.isnot(None)).all(),
            lambda r: r.key_encrypted,
            lambda r, v: setattr(r, "key_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors
        s = rotate_table(
            "inbound_attachments.key_encrypted",
            db.query(InboundAttachment).filter(InboundAttachment.key_encrypted.isnot(None)).all(),
            lambda r: r.key_encrypted,
            lambda r, v: setattr(r, "key_encrypted", v),
            is_bytes=False,
            old=old_f,
            new=new_f,
        )
        total_errors += s.errors

        end_every_session(db)

        if args.dry_run:
            db.rollback()
            print("[rotate] dry-run complete - changes ROLLED BACK")
        else:
            db.commit()
            print("[rotate] committed")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
        # A clean close for the pooled connection (see create_admin.py): left to
        # process exit it is an "Aborted connection" warning in MariaDB's log.
        engine.dispose()

    if total_errors:
        print(f"[rotate] {total_errors} row(s) could not be decrypted with EITHER key - investigate", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
