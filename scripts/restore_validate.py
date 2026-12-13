#!/usr/bin/env python3
"""Post-restore validation harness.

Run AFTER `scripts/restore.sh` finishes, while the docker stack is up.
Verifies the data layer is internally consistent so the operator
doesn't discover broken FK relationships or missing files at 9am
Monday by trying to sign in.

Checks:
- Row counts visible for headline tables (users, shares, files,
  audit_log, public_links, oidc_providers, groups).
- The database holds at least one account (a live instance has its admin).
- Every `files` row with `state IN (ready_unscanned, clean, infected)`
  has a `storage_path` the storage backend reports present (local disk or S3).
- Every `share_recipients` row references a `share_id` that exists.
- Sampled Fernet-encrypted fields actually DECRYPT under this instance's
  JWT_SECRET - and so do sampled files encrypted at rest, where any are.
  backup.sh does not capture .env, so a restore onto a host with a
  different JWT_SECRET leaves every TOTP secret, OIDC client secret, SMTP/IMAP
  password and public-link token intact but permanently unreadable - and every
  other check here still passes. Keep .env backed up separately; this check is
  what tells you if you didn't.
- Alembic schema is current (head matches the migrations dir).

Exits 0 on PASS, non-zero on any FAIL. Use from cron as a follow-up
to a restore drill, or run manually after a real restore.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Locate the backend root (the dir holding app/ + alembic.ini). The repo keeps
# it at ../backend (scripts/ is a sibling); the container image flattens both
# under /app, so scripts/ and app/ share a parent. Support both layouts.
_HERE = Path(__file__).resolve().parent
_BACKEND = next(
    (c for c in (_HERE.parent / "backend", _HERE.parent) if (c / "app").is_dir()),
    _HERE.parent / "backend",
)
sys.path.insert(0, str(_BACKEND))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.models.audit_log import AuditLog  # noqa: E402
from app.models.file import File, FileState  # noqa: E402
from app.models.oidc_provider import OIDCProvider  # noqa: E402
from app.models.public_link import PublicLink  # noqa: E402
from app.models.share import Share  # noqa: E402
from app.models.share_recipient import ShareRecipient  # noqa: E402
from app.models.user import User  # noqa: E402


def _check(name: str, ok: bool, detail: str = "") -> bool:
    marker = "PASS" if ok else "FAIL"
    print(f"  {marker}: {name}" + (f" - {detail}" if detail else ""))
    return ok


def _file_exists_check():
    """How a `File.storage_path` is looked up: through the storage backend.

    It is a locator the backend interprets, never a path to open yourself. On
    S3 it is an object key, which as a path resolves under /app, so every live
    file read as missing and the drill failed every week on any S3 instance
    holding files. Guarded like _check_encrypted_files: the drill copies this
    file into whatever backend image the host runs."""
    try:
        from app.services.storage_backend import get_storage_backend
    except ImportError:
        return lambda sp: Path(sp).is_file()
    exists = getattr(get_storage_backend(), "exists", None)
    return exists if callable(exists) else (lambda sp: Path(sp).is_file())


def _check_encrypted_files(db) -> bool:
    """Sampled files encrypted at rest decrypt under THIS instance's key.

    Without the right JWT_SECRET (backups do not contain .env) an encrypted
    file comes back intact and unreadable - the same failure as the Fernet
    fields above, but for the files themselves.

    Everything here is guarded. The weekly drill copies THIS file into whatever
    backend image the host runs, which may predate encryption at rest: then the
    service module does not exist and the schema has no `enc_version` column,
    and the check must skip, never fail or crash. Hence no top-level import of
    anything new, and the column looked up before it is used."""
    try:
        from sqlalchemy import inspect as sa_inspect

        from app.services import file_encryption
        from app.services.storage_backend import get_storage_backend
        from app.utils import file_crypto
    except ImportError:
        print("  SKIP: this image predates encryption at rest")
        return True
    try:
        columns = {c["name"] for c in sa_inspect(db.connection()).get_columns("files")}
    except Exception as e:  # pragma: no cover - a schema we cannot read is the alembic check's job
        print(f"  WARN: could not inspect the files table: {e}")
        return True
    if "enc_version" not in columns or getattr(File, "enc_version", None) is None:
        print("  SKIP: this schema predates encryption at rest")
        return True
    rows = (
        db.query(File)
        .filter(File.enc_version.isnot(None), File.storage_path.isnot(None),
                File.state.in_([FileState.clean, FileState.infected]))
        .limit(3)
        .all()
    )
    if not rows:
        print("  SKIP: no files are encrypted at rest")
        return True
    backend = get_storage_backend()
    unreadable = []
    for f in rows:
        try:
            cipher = file_encryption.cipher_for_file(f)
            with file_encryption.open_plaintext(backend, f.storage_path, cipher) as fh:
                # The first chunk authenticates the key and the header; an
                # empty file's one tag is all there is. Never the whole file.
                fh.read(file_crypto.CHUNK_SIZE)
        except Exception as e:
            unreadable.append(f"{f.id} ({type(e).__name__})")
    return _check(
        f"all {len(rows)} sampled files encrypted at rest decrypt",
        not unreadable,
        detail=(
            "JWT_SECRET does not match the one these files were encrypted under - "
            f"their contents are NOT recoverable without it. Failed: {unreadable}"
            if unreadable
            else ""
        ),
    )


def main() -> int:
    failed = 0
    db = SessionLocal()
    try:
        # 1. Row counts for headline tables.
        print("[validate] row counts:")
        counts = {}
        for model in (
            User,
            Share,
            File,
            AuditLog,
            PublicLink,
            OIDCProvider,
            ShareRecipient,
        ):
            counts[model] = db.query(model).count()
            print(f"  {model.__tablename__}: {counts[model]}")

        print("[validate] integrity:")

        # 1b. A live instance always has an account (its admin). A dump that
        # declared no tables restored onto an empty schema that alembic then
        # built, and every check below passed on zero rows.
        if not _check(
            "the restored database holds accounts",
            counts[User] > 0,
            detail="" if counts[User] else "no users: the backup restored an empty instance",
        ):
            failed += 1

        # 2. Files with storage_path exist where the storage backend keeps them.
        live_files = (
            db.execute(
                select(File.id, File.storage_path).where(
                    File.state.in_(
                        [FileState.ready_unscanned, FileState.clean, FileState.infected]
                    )
                )
            )
            .all()
        )
        exists = _file_exists_check()
        missing = [(fid, sp) for (fid, sp) in live_files if not sp or not exists(sp)]
        if not _check(
            f"all {len(live_files)} live files exist in storage",
            len(missing) == 0,
            detail=(
                f"{len(missing)} missing; first: {missing[0][0]} -> {missing[0][1]}"
                if missing
                else ""
            ),
        ):
            failed += 1

        # 3. share_recipients all reference an existing share.
        orphan_recipients = (
            db.execute(
                select(ShareRecipient.share_id)
                .outerjoin(Share, Share.id == ShareRecipient.share_id)
                .where(Share.id.is_(None))
            )
            .all()
        )
        if not _check(
            "no orphan share_recipients",
            len(orphan_recipients) == 0,
            detail=f"{len(orphan_recipients)} dangling refs" if orphan_recipients else "",
        ):
            failed += 1

        # 4. Encrypted fields actually decrypt under THIS instance's JWT_SECRET.
        #
        # This is the check that catches the worst restore failure, and the
        # reason it exists: scripts/backup.sh captures the DB, files,
        # quarantine and redis - but NOT .env, so not JWT_SECRET. Every Fernet
        # field (TOTP secrets, OIDC client secrets, SMTP/IMAP passwords,
        # public-link tokens, webhook secrets) is encrypted under a key derived
        # from it. Restore onto a host with a different JWT_SECRET and every one
        # of those rows comes back intact and undecryptable: the restore looks
        # completely successful, and stays that way until someone tries to log
        # in with 2FA (audit 2026-07-30).
        #
        # Every other check in this file passes in that scenario. This one does
        # not.
        encrypted_samples: list[tuple[str, bytes | str]] = []
        try:
            from app.models.app_setting import AppSetting
            from app.models.user_totp import UserTOTP

            for row in db.query(UserTOTP).limit(3).all():
                if row.secret_encrypted:
                    encrypted_samples.append(("users_totp.secret_encrypted", row.secret_encrypted))
            for row in db.query(OIDCProvider).limit(3).all():
                if row.client_secret_encrypted:
                    encrypted_samples.append(
                        ("oidc_providers.client_secret_encrypted", row.client_secret_encrypted)
                    )
            for row in db.query(PublicLink).limit(3).all():
                if row.token_encrypted:
                    encrypted_samples.append(("public_links.token_encrypted", row.token_encrypted))
            for row in db.query(AppSetting).filter(AppSetting.is_encrypted.is_(True)).limit(3).all():
                if row.value:
                    encrypted_samples.append((f"app_settings[{row.key}]", row.value))
        except Exception as e:  # pragma: no cover - model drift shouldn't abort the drill
            print(f"  WARN: could not collect encrypted samples: {e}")

        if not encrypted_samples:
            print(
                "  SKIP: no encrypted fields present to decrypt "
                "(no 2FA enrolments, OIDC providers, public links or encrypted settings)"
            )
        else:
            from app.utils.crypto import decrypt_setting, decrypt_totp_secret

            undecryptable = []
            for label, blob in encrypted_samples:
                try:
                    # TOTP secrets are LargeBinary and use their own helper;
                    # everything else is a Fernet token stored as text.
                    if isinstance(blob, (bytes, bytearray)):
                        decrypt_totp_secret(bytes(blob))
                    else:
                        decrypt_setting(blob)
                except Exception:
                    undecryptable.append(label)
            if not _check(
                f"all {len(encrypted_samples)} sampled encrypted fields decrypt",
                not undecryptable,
                detail=(
                    "JWT_SECRET does not match the one these rows were encrypted "
                    f"under - restore is NOT usable. Failed: {undecryptable}"
                    if undecryptable
                    else ""
                ),
            ):
                failed += 1

        # 4b. Files encrypted at rest decrypt too.
        if not _check_encrypted_files(db):
            failed += 1

        # 5. Alembic at head.
        try:
            from alembic.config import Config
            from alembic.runtime.migration import MigrationContext
            from alembic.script import ScriptDirectory

            alembic_cfg = Config(str(_BACKEND / "alembic.ini"))
            script_dir = ScriptDirectory.from_config(alembic_cfg)
            heads = set(script_dir.get_heads())
            ctx = MigrationContext.configure(db.connection())
            current = ctx.get_current_heads()
            if not _check(
                "alembic schema at head",
                set(current) == heads,
                detail=f"current={current} heads={list(heads)}",
            ):
                failed += 1
        except Exception as e:
            print(f"  WARN: could not introspect alembic head: {e}")

    finally:
        db.close()
        # A clean close for the pooled connection (see create_admin.py): left to
        # process exit it is an "Aborted connection" warning in MariaDB's log.
        engine.dispose()

    if failed:
        print(f"\n[validate] {failed} check(s) FAILED", file=sys.stderr)
        return 1
    print("\n[validate] all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
