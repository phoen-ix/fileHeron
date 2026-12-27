"""Configuration backup / restore (v1.33.0).

Disaster-recovery for an instance's *configuration* (not its shared files - those
are short-lived and deliberately excluded). An admin exports a category-selectable
backup and imports it to rebuild a crashed system.

Three moving parts:
  - ``build_backup``  - serialise the chosen categories into a versioned JSON
    container (see the format below).
  - ``parse_backup``  - validate magic + version + (passphrase) decrypt.
  - ``preview_backup`` / ``apply_backup`` - dry-run summary, then the FK-safe
    REPLACE import. Import invalidates ALL active shares (config restore changes
    the world out from under any live share) and revokes all sessions.

Backup file (``*.fhbackup.json``): the OUTER envelope is always plaintext JSON so
import can detect the secret mode without a passphrase; the payload is inline
(plaintext / ciphertext modes) or a passphrase-encrypted blob.

    {
      "magic": "FILEHERON_CONFIG_BACKUP", "format_version": 1,
      "created_at": "...", "app_version": "...", "git_sha": "...",
      "alembic_revision": "...", "secret_mode": "passphrase|ciphertext|exclude",
      "categories": [...], "include_env": false, "warnings": [...],
      "encryption": {"kdf":"scrypt","n":...,"r":...,"p":...,"salt":"<b64>"},   # passphrase only
      "payload": {...}                  # inline (plaintext/ciphertext)
      # OR "payload_encrypted": "<fernet token>"   # passphrase
    }

Secret columns (app_settings encrypted values, oidc client_secret, webhook
secret, totp secret) carry one of three shapes inside the payload depending on
secret_mode: ``{"__plain__": "..."}`` (decrypted, re-encrypted under the target's
JWT_SECRET on import), ``{"__cipher__": "..."}`` / ``{"__cipher_b64__": "..."}``
(raw blob, only decrypts if the target reuses the same JWT_SECRET), or absent
(excluded).
"""

from __future__ import annotations

import base64
import enum
import json
import logging
import os
import tempfile
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from cryptography.fernet import InvalidToken
from sqlalchemy import func, or_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from ..config import settings as cfg
from ..middleware.errors import AppError
from ..models.app_setting import AppSetting
from ..models.audit_log import AuditEventType, AuditLog
from ..models.client_employee_connection import (
    ClientEmployeeConnection,
    ConnectionSource,
)
from ..models.download_log import DownloadLog
from ..models.email_log import EmailLog
from ..models.email_template_override import EmailTemplateOverride
from ..models.file import File, FileState
from ..models.group import Group
from ..models.group_member import GroupMember
from ..models.login_attempt import LoginAttempt
from ..models.notification import Notification, NotificationCategory
from ..models.oidc_provider import OIDCProvider
from ..models.secret import Secret, SecretState
from ..models.share import Share, ShareState
from ..models.user import User, UserRole
from ..models.user_notification_preference import (
    NotificationChannel,
    UserNotificationPreference,
    UserNotificationTopicPreference,
)
from ..models.user_recovery_code import UserRecoveryCode
from ..models.user_totp import UserTOTP
from ..models.user_webauthn_credential import UserWebAuthnCredential
from ..models.webhook import Webhook
from ..utils import crypto
from ..utils.columns import declared_width
from ..utils.crypto import normalize_email
from ..utils.text import split_list
from ..utils.timeutil import utc_now
from ..version import GIT_SHA, VERSION
from . import cron_schedule, file_encryption, settings_registry
from . import file as file_svc
from . import settings as settings_svc
from . import share as share_svc
from .audit import record_audit_event
from .connection import recompute_shared_group_connections_for_user
from .erasure import ERASED_EMAIL_DOMAIN, email_change_history, erase_user, is_erased, scrub_subject_logs

logger = logging.getLogger("fileheron.config_backup")

MAGIC = "FILEHERON_CONFIG_BACKUP"
FORMAT_VERSION = 1

SECRET_MODES = ("passphrase", "ciphertext", "exclude")

# Runtime / cron state - looks like config but isn't; never exported.
_TRANSIENT_SETTING_KEYS = {
    settings_svc.Keys.IMAP_LAST_POLL_AT,
    settings_svc.Keys.IMAP_LAST_SUCCESS_AT,
    settings_svc.Keys.IMAP_LAST_UID,
    settings_svc.Keys.IMAP_UIDVALIDITY,
    settings_svc.Keys.STORAGE_CRITICAL_LOW,
    # Runtime drain state - exporting it would re-arm maintenance mode (and a
    # past-deadline pending update that drain_pending_update fires at once) on
    # every restore, so keep it out of the portable config backup.
    settings_svc.Keys.MAINTENANCE_ENABLED,
    settings_svc.Keys.MAINTENANCE_PENDING_UPDATE,
    # About THIS instance's update history: a restore elsewhere must neither
    # skip a release it never tried nor report a job it never ran.
    settings_svc.Keys.UPDATES_AUTO_SKIP_TAG,
    settings_svc.Keys.MAINTENANCE_HANDOFF_JOB,
    # About THIS install's .env: another instance's "I have stored a copy"
    # says nothing about the file here.
    settings_svc.Keys.OPS_ENV_COPY_CONFIRMED_AT,
    settings_svc.Keys.MAINTENANCE_ROLLBACK_JOB,
    settings_svc.Keys.STORAGE_ENCRYPT_LAST_RUN,
    # The sticky "setup happened" flag (services/setup.py): the import's
    # settings wipe deleted it whenever the backup lacked it, reopening the
    # reversible "an enabled admin exists" fallback (audit B1-07).
    settings_svc.Keys.SETUP_COMPLETED_AT,
    # A restored stamp under 6 h old let the drain worker lift the maintenance
    # window an operator had opened for the restore (audit B6-10).
    settings_svc.Keys.MAINTENANCE_UPDATE_HANDOFF_AT,
}
# Exported by every build until they joined the set above, so finding them in
# a backup says nothing odd about the file.
_LATE_TRANSIENT_KEYS = {
    settings_svc.Keys.SETUP_COMPLETED_AT,
    settings_svc.Keys.MAINTENANCE_UPDATE_HANDOFF_AT,
}
# The release cache (`release_check.CacheKeys`): what the last check saw.
_RELEASE_CACHE_PREFIX = "release."


def _is_transient(key: str) -> bool:
    """Instance state, never exported and never imported - an import keeps
    this instance's own. Beside the listed keys, the keys that are written per
    task or per check: restored, a day-old `cron.<task>.last_run_at` made every
    daily task whose slot had passed due on the next tick - `auto_update`
    included, installing a release from the backup's cached one at midday
    instead of its nightly slot (audit B7-11)."""
    return key in _TRANSIENT_SETTING_KEYS or key.startswith(_RELEASE_CACHE_PREFIX) or cron_schedule.is_clock_key(key)


# Logo locators are system-specific (absolute paths / object keys); the bytes
# travel in the branding_logo section and locators are regenerated on import.
_LOGO_LOCATOR_KEYS = {
    settings_svc.Keys.BRANDING_LOGO_LOCATOR,
    settings_svc.Keys.BRANDING_LOGO_PNG_LOCATOR,
}
# app_settings whose JSON value embeds user / group IDs that must be remapped
# through the identity import.
_JSON_USER_ID_KEYS = {
    settings_svc.Keys.API_TOKEN_ALLOWED_USERS,
    settings_svc.Keys.PUBLIC_LINK_ALLOWED_USERS,
    settings_svc.Keys.SHARE_APPROVAL_APPROVER_USERS,
    settings_svc.Keys.SECRETS_SEND_ALLOWED_USERS,
    settings_svc.Keys.SECRETS_EXTERNAL_ALLOWED_USERS,
}
_JSON_GROUP_ID_KEYS = {
    settings_svc.Keys.API_TOKEN_ALLOWED_GROUPS,
    settings_svc.Keys.PUBLIC_LINK_ALLOWED_GROUPS,
    settings_svc.Keys.TWOFA_REQUIRED_GROUPS,
    settings_svc.Keys.SHARE_APPROVAL_APPROVER_GROUPS,
    settings_svc.Keys.SECRETS_SEND_ALLOWED_GROUPS,
    settings_svc.Keys.SECRETS_EXTERNAL_ALLOWED_GROUPS,
}
# os.environ keys captured into the optional env snapshot. Hardcoded whitelist -
# we NEVER dump **os.environ.
_ENV_WHITELIST = (
    "JWT_SECRET",
    "DB_HOST",
    "DB_PORT",
    "DB_USER",
    "DB_PASSWORD",
    "DB_NAME",
    "TUS_HOOK_SECRET",
    "APP_URL",
    "REDIS_HOST",
    "REDIS_PORT",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "SMTP_FROM_EMAIL",
    "SMTP_FROM_NAME",
    "STORAGE_BACKEND",
    "STORAGE_ROOT",
    "S3_ENDPOINT_URL",
    "S3_BUCKET",
    "S3_REGION",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "S3_KEY_PREFIX",
)


# ---------------------------------------------------------------------------
# Generic column (de)serialisation
# ---------------------------------------------------------------------------


def _columns(model):
    """The mapped columns, keyed by ORM ATTRIBUTE name.

    `sa_inspect(model).columns` is the *table* collection, keyed by DB column
    name - and the two diverge wherever a model renames a column. `AuditLog`
    does exactly that (`extra` -> `metadata_json`), and both sides of this
    module speak ORM names: `_row_to_dict` uses getattr, `_build` passes
    kwargs to the constructor. So exporting the `logs` category raised
    AttributeError on the first audit row - which every real instance has,
    making that whole category unusable - and importing one would have raised
    TypeError. Found while testing the audit-preservation fix, 2026-07-30."""
    mapper = sa_inspect(model).mapper
    return [
        SimpleNamespace(key=attr.key, name=attr.expression.key, type=attr.expression.type)
        for attr in mapper.column_attrs
    ]


def _enc(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, bytes):
        return {"__b64__": base64.b64encode(v).decode("ascii")}
    if isinstance(v, datetime):
        return {"__dt__": v.isoformat()}
    if isinstance(v, enum.Enum):
        return v.value
    return v


def _dec(v: Any, coltype: Any = None) -> Any:
    if v is None:
        return None
    if isinstance(v, dict):
        if "__b64__" in v:
            return base64.b64decode(v["__b64__"])
        if "__dt__" in v:
            return datetime.fromisoformat(v["__dt__"])
    if coltype is not None:
        ec = getattr(coltype, "enum_class", None)
        if ec is not None and isinstance(v, str):
            return ec(v)
    return v


def _dt(v: Any) -> Any:
    """Decode a datetime field on a hand-built row (no coltype context)."""
    if isinstance(v, dict) and "__dt__" in v:
        return datetime.fromisoformat(v["__dt__"])
    return v


def _row_to_dict(obj, *, drop: frozenset[str] = frozenset()) -> dict:
    out: dict[str, Any] = {}
    for col in _columns(type(obj)):
        if col.key in drop:
            continue
        out[col.key] = _enc(getattr(obj, col.key))
    return out


def _build(model, data: dict, *, overrides: dict | None = None, skip: frozenset[str] = frozenset()):
    cols = {c.key: c for c in _columns(model)}
    # Accept a raw DB column name too, so a payload written before _columns
    # started speaking ORM names still loads.
    aliases = {c.name: c.key for c in _columns(model) if c.name != c.key}
    kwargs: dict[str, Any] = {}
    for raw_key, v in data.items():
        if raw_key in skip:
            continue
        k = aliases.get(raw_key, raw_key)
        col = cols.get(k)
        if col is None:
            continue
        kwargs[k] = _dec(v, col.type)
    if overrides:
        kwargs.update(overrides)
    return model(**kwargs)


# ---------------------------------------------------------------------------
# Secret transforms
# ---------------------------------------------------------------------------


def _emit_secret_str(stored: str | None, *, mode: str, warnings: list[str], label: str):
    """app_settings encrypted value / oidc client_secret / webhook secret -
    all stored as a Fernet ASCII string (or ``""`` when unset)."""
    if not stored:
        return None
    if mode == "exclude":
        return None
    if mode == "ciphertext":
        return {"__cipher__": stored}
    try:
        return {"__plain__": crypto.decrypt_setting(stored)}
    except Exception:
        warnings.append(f"could not decrypt {label}; exported without it")
        return None


def _emit_secret_totp(stored: bytes | None, *, mode: str, warnings: list[str], label: str):
    if not stored:
        return None
    if mode == "exclude":
        return None
    if mode == "ciphertext":
        return {"__cipher_b64__": base64.b64encode(stored).decode("ascii")}
    try:
        return {"__plain__": crypto.decrypt_totp_secret(stored)}
    except Exception:
        warnings.append(f"could not decrypt {label}; exported without it")
        return None


def _ingest_secret_str(val: Any) -> str | None:
    """-> stored Fernet ASCII string (re-encrypted under the target JWT_SECRET
    for ``__plain__``, verbatim for ``__cipher__``), or None to leave unset."""
    if not isinstance(val, dict):
        return None
    if "__plain__" in val:
        return crypto.encrypt_setting(val["__plain__"])
    if "__cipher__" in val:
        return val["__cipher__"]
    return None


def _ingest_secret_totp(val: Any) -> bytes | None:
    if not isinstance(val, dict):
        return None
    if "__plain__" in val:
        return crypto.encrypt_totp_secret(val["__plain__"])
    if "__cipher_b64__" in val:
        return base64.b64decode(val["__cipher_b64__"])
    return None


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def capture_env_snapshot() -> dict[str, str]:
    return {k: os.environ[k] for k in _ENV_WHITELIST if k in os.environ}


def _current_alembic_revision(db: Session) -> str | None:
    try:
        from alembic.runtime.migration import MigrationContext

        # `configure` is alembic's constructor. `from_connection` does not
        # exist - it raised AttributeError, which the except below swallowed,
        # so this returned None on every call and `_version_warning` (which
        # needs BOTH revisions) could never produce a warning. Every backup
        # written before this recorded "alembic_revision": null.
        return MigrationContext.configure(db.connection()).get_current_revision()
    except Exception:
        return None


def _export_logo(db: Session, warnings: list[str]) -> dict:
    loc = settings_svc.get(db, settings_svc.Keys.BRANDING_LOGO_LOCATOR)
    if not loc:
        return {"present": False}
    from .storage_backend import get_storage_backend

    backend = get_storage_backend()
    out: dict[str, Any] = {"present": True}
    try:
        with backend.open(loc) as fh:
            out["original_b64"] = base64.b64encode(fh.read()).decode("ascii")
    except Exception:
        warnings.append("branding logo bytes unreadable; skipped")
        return {"present": False}
    png = settings_svc.get(db, settings_svc.Keys.BRANDING_LOGO_PNG_LOCATOR)
    if png:
        try:
            with backend.open(png) as fh:
                out["png_b64"] = base64.b64encode(fh.read()).decode("ascii")
        except Exception:
            warnings.append("branding logo PNG rendition unreadable; skipped")
    return out


def _listed_ids(value: Any) -> list:
    try:
        ids = json.loads(value)
    except TypeError, ValueError:
        return []
    return ids if isinstance(ids, list) else []


def export_settings_branding(db: Session, *, mode: str, warnings: list[str]) -> dict:
    rows: list[dict] = []
    allowed_users: set[int] = set()
    allowed_groups: set[int] = set()
    for s in db.query(AppSetting).all():
        if _is_transient(s.key) or s.key in _LOGO_LOCATOR_KEYS:
            continue
        # The key decides the shape, not the stored flag. Older imports took
        # the flag from the file, so a hand-edited one could leave
        # smtp.password stored in clear - which then left in clear in every
        # mode (audit B6-13) - or another key encrypted, which the import now
        # refuses.
        if s.key in settings_svc.ENCRYPTED_KEYS:
            stored = s.value if s.is_encrypted else (s.value and crypto.encrypt_setting(s.value))
            rows.append(
                {
                    "key": s.key,
                    "is_encrypted": True,
                    "secret": _emit_secret_str(stored, mode=mode, warnings=warnings, label=f"setting {s.key}"),
                }
            )
            continue
        value = s.value
        if s.is_encrypted:
            try:
                value = crypto.decrypt_setting(s.value)
            except Exception:
                warnings.append(f"could not decrypt setting {s.key}; exported without it")
                continue
        rows.append({"key": s.key, "is_encrypted": False, "value": value})
        if s.key in _JSON_USER_ID_KEYS:
            allowed_users.update(i for i in _listed_ids(value) if isinstance(i, int))
        elif s.key in _JSON_GROUP_ID_KEYS:
            allowed_groups.update(i for i in _listed_ids(value) if isinstance(i, int))
    overrides = [
        _row_to_dict(o, drop=frozenset({"id", "updated_by_id"})) for o in db.query(EmailTemplateOverride).all()
    ]
    return {
        "app_settings": rows,
        "branding_logo": _export_logo(db, warnings),
        "email_template_overrides": overrides,
        # Who each allowlisted id IS. An import without the identity categories
        # has no id map, and the same number on another instance is somebody
        # else (_remap_by_natural_key).
        "allowlist_users": {
            str(i): email for i, email in db.query(User.id, User.email).filter(User.id.in_(allowed_users))
        },
        "allowlist_groups": {
            str(i): name for i, name in db.query(Group.id, Group.name_normalized).filter(Group.id.in_(allowed_groups))
        },
    }


def export_oidc_webhooks(db: Session, *, mode: str, warnings: list[str]) -> dict:
    providers = []
    for p in db.query(OIDCProvider).all():
        d = _row_to_dict(
            p, drop=frozenset({"client_secret_encrypted", "created_by_id", "updated_by_id", "created_at", "updated_at"})
        )
        d["client_secret_encrypted"] = _emit_secret_str(
            p.client_secret_encrypted,
            mode=mode,
            warnings=warnings,
            label=f"OIDC provider {p.name} secret",
        )
        providers.append(d)
    hooks = []
    for w in db.query(Webhook).all():
        d = _row_to_dict(w, drop=frozenset({"id", "secret_encrypted", "created_by_id", "created_at", "updated_at"}))
        d["secret_encrypted"] = _emit_secret_str(
            w.secret_encrypted,
            mode=mode,
            warnings=warnings,
            label=f"webhook {w.name} secret",
        )
        hooks.append(d)
    return {"oidc_providers": providers, "webhooks": hooks}


def export_groups(db: Session) -> dict:
    groups = [
        {
            "id": g.id,
            "name": g.name,
            "name_normalized": g.name_normalized,
            "description": g.description,
            "members_see_uploads": g.members_see_uploads,
            "created_by_id": g.created_by_id,
        }
        for g in db.query(Group).all()
    ]
    # The member's email rides along for an import without the users category,
    # which has no id map to put them back with.
    members = [
        {"group_id": m.group_id, "user_id": m.user_id, "user_email": email, "joined_at": _enc(m.joined_at)}
        for m, email in db.query(GroupMember, User.email).join(User, User.id == GroupMember.user_id).all()
    ]
    return {"groups": groups, "group_members": members}


def _known_category(model):
    return model.category.in_(list(NotificationCategory))


def export_users(db: Session, *, mode: str, warnings: list[str]) -> dict:
    users = [
        _row_to_dict(u, drop=frozenset({"failed_login_count", "locked_until", "lockout_email_sent_at"}))
        for u in db.query(User).all()
    ]
    totp = [
        {
            "user_id": t.user_id,
            "secret": _emit_secret_totp(
                t.secret_encrypted,
                mode=mode,
                warnings=warnings,
                label=f"TOTP secret for user {t.user_id}",
            ),
            "enabled_at": _enc(t.enabled_at),
            "last_used_counter": t.last_used_counter,
        }
        for t in db.query(UserTOTP).all()
    ]
    recovery = [
        {
            "user_id": r.user_id,
            "code_hash": r.code_hash,
            "created_at": _enc(r.created_at),
            "used_at": _enc(r.used_at),
        }
        for r in db.query(UserRecoveryCode).all()
    ]
    webauthn = [_row_to_dict(c, drop=frozenset({"id"})) for c in db.query(UserWebAuthnCredential).all()]
    # A category a newer release wrote (this one rolled back to) is left out:
    # the import validates every category and would refuse the whole file.
    prefs = [
        {"user_id": p.user_id, "category": p.category.value, "channel": p.channel.value}
        for p in db.query(UserNotificationPreference).filter(_known_category(UserNotificationPreference))
    ]
    topic_prefs = [
        {
            "user_id": p.user_id,
            "category": p.category.value,
            "topic": p.topic,
            "channel": p.channel.value,
        }
        for p in db.query(UserNotificationTopicPreference).filter(_known_category(UserNotificationTopicPreference))
    ]
    # invite-source connections are sticky and not derivable from group
    # membership, so they must travel in the backup; shared_group rows are
    # recomputed on import instead.
    connections = [
        {
            "client_user_id": c.client_user_id,
            "employee_user_id": c.employee_user_id,
            "created_at": _enc(c.created_at),
        }
        for c in db.query(ClientEmployeeConnection)
        .filter(ClientEmployeeConnection.source == ConnectionSource.invite)
        .all()
    ]
    return {
        "users": users,
        "user_totp": totp,
        "user_recovery_codes": recovery,
        "user_webauthn_credentials": webauthn,
        "user_notification_preferences": prefs,
        "user_notification_topic_preferences": topic_prefs,
        "client_employee_connections": connections,
    }


# The `logs` category is the only unbounded thing in a backup: a year of
# retention is hundreds of thousands of rows, email_log carries whole message
# bodies, and the export holds four copies at once (ORM rows, dicts, the JSON
# string, the encrypted blob). That OOM-killed the container of the very
# instance an admin was taking a disaster-recovery backup from. Truncating
# costs nothing real: import refuses any file over 50 MB, so an untruncated log
# export could not have been restored anyway.
_MAX_EXPORT_LOG_ROWS = 25_000

# The column of each log table that names a person, and where the logs section
# records who each of those ids is - for an import without the users category,
# which has no id map (see `_log_users_by_email`).
_LOG_USER_FKS = {
    "audit_log": "actor_user_id",
    "email_log": "recipient_user_id",
    "download_log": "accessed_by_user_id",
    "notifications": "user_id",
}
_LOG_USERS_KEY = "log_users"


def _log_counts(lg: dict) -> dict[str, int]:
    return {k: len(v) for k, v in lg.items() if k != _LOG_USERS_KEY}


def export_logs(db: Session, *, warnings: list[str]) -> dict:
    from sqlalchemy.orm import undefer

    def _dump(model, *, options=(), where=()):
        rows = (
            db.query(model)
            .options(*options)
            .filter(*where)
            .order_by(model.id.desc())
            .limit(_MAX_EXPORT_LOG_ROWS + 1)
            .all()
        )
        if len(rows) > _MAX_EXPORT_LOG_ROWS:
            rows = rows[:_MAX_EXPORT_LOG_ROWS]
            warnings.append(f"{model.__tablename__}: exported only the newest {_MAX_EXPORT_LOG_ROWS} rows")
        return [_row_to_dict(r, drop=frozenset({"id"})) for r in reversed(rows)]

    out: dict[str, Any] = {
        "audit_log": _dump(AuditLog),
        # body_text / body_html are deferred on the model, so _row_to_dict's
        # getattr over every column fired two extra SELECTs per row and pulled
        # the bodies in one at a time anyway. Load them with the row.
        "email_log": _dump(
            EmailLog,
            options=(undefer(EmailLog.body_text), undefer(EmailLog.body_html)),
        ),
        "download_log": _dump(DownloadLog),
        "login_attempts": _dump(LoginAttempt),
        "notifications": _dump(Notification, where=(_known_category(Notification),)),
    }
    named = {row[fk] for table, fk in _LOG_USER_FKS.items() for row in out[table] if isinstance(row.get(fk), int)}
    out[_LOG_USERS_KEY] = {str(i): email for i, email in db.query(User.id, User.email).filter(User.id.in_(named))}
    return out


def build_backup(
    db: Session,
    *,
    categories: Sequence[str],
    secret_mode: str,
    passphrase: str | None,
    include_env: bool,
) -> bytes:
    warnings: list[str] = []
    payload: dict[str, Any] = {}
    if "settings_branding" in categories:
        payload["settings_branding"] = export_settings_branding(db, mode=secret_mode, warnings=warnings)
    if "oidc_webhooks" in categories:
        payload["oidc_webhooks"] = export_oidc_webhooks(db, mode=secret_mode, warnings=warnings)
    if "groups" in categories:
        payload["groups"] = export_groups(db)
    if "users" in categories:
        payload["users"] = export_users(db, mode=secret_mode, warnings=warnings)
    if "logs" in categories:
        payload["logs"] = export_logs(db, warnings=warnings)
    if include_env:
        payload["env_snapshot"] = capture_env_snapshot()

    envelope: dict[str, Any] = {
        "magic": MAGIC,
        "format_version": FORMAT_VERSION,
        "created_at": utc_now().isoformat(),
        "app_version": VERSION,
        "git_sha": GIT_SHA,
        "alembic_revision": _current_alembic_revision(db),
        "secret_mode": secret_mode,
        "categories": list(categories),
        "include_env": include_env,
        "warnings": warnings,
    }
    if secret_mode == "passphrase":
        assert passphrase
        salt = crypto.new_backup_salt()
        envelope["encryption"] = {
            "kdf": "scrypt",
            "n": crypto.SCRYPT_N,
            "r": crypto.SCRYPT_R,
            "p": crypto.SCRYPT_P,
            "salt": base64.b64encode(salt).decode("ascii"),
            "version": 1,
        }
        envelope["payload_encrypted"] = crypto.encrypt_with_passphrase(
            json.dumps(payload).encode("utf-8"), passphrase, salt
        )
    else:
        envelope["payload"] = payload
    return json.dumps(envelope, indent=2).encode("utf-8")


# ---------------------------------------------------------------------------
# Parse
# ---------------------------------------------------------------------------


@dataclass
class ParsedBackup:
    secret_mode: str
    categories: list[str]
    include_env: bool
    payload: dict
    app_version: str | None
    git_sha: str | None
    alembic_revision: str | None
    created_at: str | None
    warnings: list[str] = field(default_factory=list)


def parse_backup(raw: bytes, *, passphrase: str | None) -> ParsedBackup:
    try:
        env = json.loads(raw)
    except Exception as e:
        raise AppError(400, "BACKUP_CORRUPT", "File is not valid JSON.") from e
    if not isinstance(env, dict) or env.get("magic") != MAGIC:
        raise AppError(400, "BACKUP_CORRUPT", "Not a fileHeron configuration backup.")
    fmt = env.get("format_version")
    if not isinstance(fmt, int) or fmt > FORMAT_VERSION:
        raise AppError(
            409,
            "BACKUP_VERSION_INCOMPATIBLE",
            f"Backup format v{fmt} is newer than this system supports (v{FORMAT_VERSION}). "
            "Update fileHeron before importing.",
        )
    secret_mode = env.get("secret_mode")
    if secret_mode not in SECRET_MODES:
        raise AppError(400, "BACKUP_CORRUPT", "Unknown or missing secret mode.")

    if secret_mode == "passphrase":
        if not passphrase:
            raise AppError(
                400,
                "BACKUP_PASSPHRASE_REQUIRED",
                "This backup is passphrase-encrypted; a passphrase is required.",
            )
        enc = env.get("encryption") or {}
        try:
            salt = base64.b64decode(enc["salt"])
            token = env["payload_encrypted"]
        except (KeyError, ValueError, TypeError) as e:
            raise AppError(400, "BACKUP_CORRUPT", "Encrypted backup is malformed.") from e
        try:
            kdf_n = int(enc.get("n", crypto.SCRYPT_N))
            kdf_r = int(enc.get("r", crypto.SCRYPT_R))
            kdf_p = int(enc.get("p", crypto.SCRYPT_P))
        except (TypeError, ValueError) as e:
            # These three numbers come out of the cleartext envelope, so a
            # hand-edited or truncated file can put a string or a null where an
            # integer belongs. That is a corrupt backup and has to read as one,
            # not as an unhandled 500 out of int().
            raise AppError(
                400,
                "BACKUP_CORRUPT",
                "Backup declares unsupported key-derivation parameters.",
            ) from e
        try:
            raw_payload = crypto.decrypt_with_passphrase(
                token,
                passphrase,
                salt,
                n=kdf_n,
                r=kdf_r,
                p=kdf_p,
            )
        except crypto.ScryptParamsRejectedError as e:
            # A crafted envelope can ask for terabytes of scrypt memory; refuse
            # before the KDF runs rather than OOM the container.
            raise AppError(
                400,
                "BACKUP_CORRUPT",
                "Backup declares unsupported key-derivation parameters.",
            ) from e
        except InvalidToken as e:
            raise AppError(400, "BACKUP_BAD_PASSPHRASE", "Wrong passphrase, or the backup is corrupted.") from e
        try:
            payload = json.loads(raw_payload)
        except Exception as e:
            raise AppError(400, "BACKUP_CORRUPT", "Decrypted payload is not valid JSON.") from e
    else:
        payload = env.get("payload")
        if not isinstance(payload, dict):
            raise AppError(400, "BACKUP_CORRUPT", "Backup is missing its payload.")

    return ParsedBackup(
        secret_mode=secret_mode,
        categories=list(env.get("categories") or []),
        include_env=bool(env.get("include_env")),
        payload=payload,
        app_version=env.get("app_version"),
        git_sha=env.get("git_sha"),
        alembic_revision=env.get("alembic_revision"),
        created_at=env.get("created_at"),
        warnings=list(env.get("warnings") or []),
    )


# ---------------------------------------------------------------------------
# Import summary
# ---------------------------------------------------------------------------


@dataclass
class ImportSummary:
    dry_run: bool
    secret_mode: str
    categories: list[str]
    shares_to_invalidate: int = 0
    files_deleted: int = 0
    # Active secrets the import burns (v2.24.0): their recipient rows point at
    # identities and groups the import rewrites.
    secrets_to_burn: int = 0
    secret_requests_to_cancel: int = 0
    counts: dict[str, Any] = field(default_factory=dict)
    purged_users: list[str] = field(default_factory=list)
    purged_groups: list[str] = field(default_factory=list)
    sessions_revoked: int = 0
    env_snapshot_present: bool = False
    env_dotenv: str | None = None
    version_warning: str | None = None
    warnings: list[str] = field(default_factory=list)
    # What the import INSTALLS, named rather than counted - see the dry-run
    # builder. An admin approving a restore has to be able to see the identities
    # and the outbound endpoints it brings with it (audit #2).
    admins_installed: list[str] = field(default_factory=list)
    oidc_issuers: list[str] = field(default_factory=list)
    webhook_urls: list[str] = field(default_factory=list)
    # And the settings that decide where mail, alerts and update checks go, and
    # whether new uploads are encrypted - plain rows reloaded verbatim, which no
    # other line named (audit B6-08).
    smtp_relay: str | None = None
    smtp_user: str | None = None
    error_alert_recipients: list[str] = field(default_factory=list)
    updates_api_url: str | None = None
    encryption_at_rest_turned: Literal["on", "off"] | None = None


def _plain_settings(sb: dict) -> dict[str, Any]:
    """The settings a backup carries in the clear, as step 6 writes them."""
    return {row["key"]: row.get("value") for row in sb.get("app_settings", []) if not row.get("is_encrypted")}


def _encrypts_at_rest(plain: dict[str, Any]) -> bool:
    # A backup without the row turns the switch off: the import replaces the
    # whole table, and the default is off.
    return settings_svc.parse_bool(plain.get(settings_svc.Keys.STORAGE_ENCRYPT_AT_REST), False)


def _name_installed_settings(db: Session, sb: dict, summary: ImportSummary) -> None:
    from .release_check import DEFAULT_UPDATES_API_URL

    keys = settings_svc.Keys
    plain = _plain_settings(sb)
    host = plain.get(keys.SMTP_HOST)
    if host:
        port = plain.get(keys.SMTP_PORT)
        summary.smtp_relay = f"{host}:{port}" if port else host
        summary.smtp_user = plain.get(keys.SMTP_USER) or None
    if (plain.get(keys.ERROR_ALERT_RECIPIENTS_MODE) or "").strip().lower() == "custom":
        summary.error_alert_recipients = split_list(plain.get(keys.ERROR_ALERT_CUSTOM_RECIPIENTS))
    api_url = plain.get(keys.UPDATES_API_URL)
    if api_url and api_url != DEFAULT_UPDATES_API_URL:
        summary.updates_api_url = api_url
    encrypting = _encrypts_at_rest(plain)
    if encrypting != file_encryption.is_enabled(db):
        summary.encryption_at_rest_turned = "on" if encrypting else "off"


_ACTOR_KEPT_WARNING = "the importing admin was not in the backup; account kept to preserve the audit trail"


def _skipped_erased_warning(n: int) -> str:
    return (
        f"{n} user(s) in this backup were erased on this instance under the right to "
        "erasure; they were NOT recreated and their tombstones were kept"
    )


def _version_warning(db: Session, parsed: ParsedBackup) -> str | None:
    cur = _current_alembic_revision(db)
    bak = parsed.alembic_revision
    if bak and cur and bak != cur:
        return (
            f"Backup was taken at schema revision {bak}; this system is at {cur}. "
            "Import will proceed - review for configuration drift afterwards."
        )
    return None


def _render_dotenv(snapshot: dict[str, str]) -> str:
    return "\n".join(f"{k}={v}" for k, v in snapshot.items())


# ---------------------------------------------------------------------------
# Preview (dry run - no writes)
# ---------------------------------------------------------------------------


def preview_backup(db: Session, parsed: ParsedBackup, *, actor: User) -> ImportSummary:
    p = parsed.payload
    # The same up-front check the import runs: a hand-edited backup answered
    # 400 BACKUP_CORRUPT on Import but 500 on Preview, which reads the same
    # rows without the guard (audit 2026-11-08).
    _validate_backup_payload(p, actor)
    summary = ImportSummary(
        dry_run=True,
        secret_mode=parsed.secret_mode,
        categories=parsed.categories,
        version_warning=_version_warning(db, parsed),
        warnings=list(parsed.warnings),
    )
    summary.shares_to_invalidate = db.query(Share).filter(Share.state == ShareState.active).count()
    summary.secrets_to_burn = db.query(Secret).filter(Secret.state == SecretState.active).count()
    from ..models.secret_request import SecretRequest, SecretRequestState

    summary.secret_requests_to_cancel = (
        db.query(SecretRequest).filter(SecretRequest.state == SecretRequestState.open).count()
    )
    if "settings_branding" in p:
        sb = p["settings_branding"]
        summary.counts["app_settings"] = len(sb.get("app_settings", []))
        summary.counts["branding_logo"] = bool(sb.get("branding_logo", {}).get("present"))
        _name_installed_settings(db, sb, summary)
        # What step 6 will drop from, or keep in, the allowlists - said before
        # the irreversible part, not only in the import's own result.
        for key, val in _plain_settings(sb).items():
            if (key in _JSON_USER_ID_KEYS and "users" not in p) or (key in _JSON_GROUP_ID_KEYS and "groups" not in p):
                _remap_by_natural_key(db, key, val, sb=sb, warnings=summary.warnings)
    if "oidc_webhooks" in p:
        ow = p["oidc_webhooks"]
        summary.counts["oidc_providers"] = len(ow.get("oidc_providers", []))
        summary.counts["webhooks"] = len(ow.get("webhooks", []))
    if "groups" in p:
        backup_nn = {g["name_normalized"] for g in p["groups"].get("groups", [])}
        summary.counts["groups"] = len(backup_nn)
        summary.counts["group_members"] = len(p["groups"].get("group_members", []))
        summary.purged_groups = sorted(g.name for g in db.query(Group).all() if g.name_normalized not in backup_nn)
    if "users" in p:
        # apply_backup's rules, not set arithmetic on emails: it skips a backup
        # row whose id is a tombstone here and keeps every tombstone and the
        # importing admin, so the preview listed purges and counted inserts and
        # admins that never happen - and the skip was said only afterwards
        # (audit B6-12).
        local = db.query(User).all()
        erased_ids = {u.id for u in local if is_erased(u)}
        rows = p["users"].get("users", [])
        restored = [u for u in rows if u.get("id") not in erased_ids]
        existing_emails = {u.email for u in local}
        restored_emails = {normalize_email(u["email"]) for u in restored}
        backup_emails = {normalize_email(u["email"]) for u in rows}
        summary.counts["users_total"] = len(backup_emails)
        summary.counts["users_insert"] = len(restored_emails - existing_emails)
        summary.counts["users_update"] = len(restored_emails & existing_emails)
        if skipped := len(rows) - len(restored):
            summary.counts["users_skipped_erased"] = skipped
            summary.warnings.append(_skipped_erased_warning(skipped))
        summary.purged_users = sorted(
            u.email for u in local if u.email not in backup_emails and not is_erased(u) and u.id != actor.id
        )
        if actor.email not in backup_emails:
            summary.warnings.append(_ACTOR_KEPT_WARNING)
        # Name the ADMINS the import installs. "users_insert: 6" told an admin
        # nothing about what they were approving: a backup handed over "from the
        # old server" can carry an admin row with a known password hash, and the
        # preview had no way to show it (audit #2).
        summary.admins_installed = sorted(
            normalize_email(u["email"]) for u in restored if str(u.get("role", "")).endswith("admin")
        )
    ow = p.get("oidc_webhooks", {})
    if ow:
        # Same reasoning: an OIDC provider pointing at an attacker's IdP, or a
        # webhook shipping every share event to an external host, is a durable
        # grant that survives the admin rotating their own password.
        summary.oidc_issuers = sorted(str(d.get("issuer_url") or "") for d in ow.get("oidc_providers", []))
        summary.webhook_urls = sorted(str(d.get("url") or "") for d in ow.get("webhooks", []))
    if "logs" in p:
        summary.counts["logs"] = _log_counts(p["logs"])
    if "env_snapshot" in p:
        summary.env_snapshot_present = True
        summary.env_dotenv = _render_dotenv(p["env_snapshot"])
    return summary


# ---------------------------------------------------------------------------
# Apply (REPLACE import)
# ---------------------------------------------------------------------------


def _remap_json_ids(val: str | None, idmap: dict[int, int]) -> str:
    if not val:
        return val or "[]"
    try:
        ids = json.loads(val)
    except Exception:
        return val
    if not isinstance(ids, list):
        return val
    return json.dumps([idmap[i] for i in ids if i in idmap])


def _natural_keys(raw: Any) -> dict[str, str]:
    return {str(k): v for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}


def _remap_by_natural_key(db: Session, key: str, val: Any, *, sb: dict, warnings: list[str]) -> Any:
    """Map each id of an allowlist through what the export recorded it stands
    for (a user's email, a group's normalised name) to the row that carries
    that here.

    Used when the backup carries no identity category to remap with. Keeping
    any id that merely has a local row granted the privilege to whoever holds
    that number on this instance (audit B6-07), so an id with no match - or none
    recorded, as in a backup made before the export wrote them - is dropped and
    named. Not from the 2FA list: there a drop lifts the requirement
    (`twofa_policy` reads an empty list as no group), so an id that still names
    a group here is kept, and named - asking too many for 2FA is the safe side.
    The preview runs this too, so the lines are read before the import.
    """
    try:
        ids = json.loads(val)
    except TypeError, ValueError:
        return val
    if not isinstance(ids, list):
        return val
    by_group = key in _JSON_GROUP_ID_KEYS
    named = _natural_keys(sb.get("allowlist_groups" if by_group else "allowlist_users"))
    name_col, id_col = (Group.name_normalized, Group.id) if by_group else (User.email, User.id)
    local = dict(db.query(name_col, id_col).filter(name_col.in_(set(named.values()))))
    still_here: set[int] = set()
    if key == settings_svc.Keys.TWOFA_REQUIRED_GROUPS:
        numbers = [i for i in ids if isinstance(i, int)]
        still_here = {i for (i,) in db.query(Group.id).filter(Group.id.in_(numbers))}
    out: list[int] = []
    kept = []
    dropped = []
    for i in ids:
        local_id = local.get(named.get(str(i), ""))
        if local_id is not None:
            out.append(local_id)
        elif isinstance(i, int) and i in still_here:
            out.append(i)
            kept.append(i)
        else:
            dropped.append(i)
    if dropped:
        warnings.append(
            f"{key}: dropped {len(dropped)} id(s) ({dropped}) - nothing on this "
            "instance has the email or group name the backup recorded for them, "
            "and a bare id would name whoever holds that number here."
        )
    if kept:
        warnings.append(
            f"{key}: kept {len(kept)} id(s) ({kept}) the backup does not name a group "
            "here for - a group on this instance has that id, and dropping it would "
            "lift mandatory 2FA from its members; check which groups must use 2FA."
        )
    return json.dumps(out)


def _log_users_by_email(db, lg: dict, *, erased: set[int]) -> dict[int, int]:
    """The id map for a logs import WITHOUT the users category: each id the
    logs name, through the email the export recorded for it, to the account
    that has that email here. A bare id is never trusted - that number here is
    somebody else, and their bell would show another person's notifications.

    The one exception is an id that is a tombstone here and whose email matched
    nothing: it keeps its tombstone, so the scrub in step 7 treats the rows as
    the erasure did. Wrongly claimed, another instance's rows are anonymised
    rather than handed to a live account."""
    named = _natural_keys(lg.get(_LOG_USERS_KEY))
    local = dict(db.query(User.email, User.id).filter(User.email.in_(set(named.values()))))
    out = {int(k): local[e] for k, e in named.items() if k.isdecimal() and e in local}
    for i in erased:
        out.setdefault(i, i)
    return out


def _restore_log(
    db,
    model,
    rows,
    *,
    user_fk,
    user_id_map,
    required_user=False,
    fk_present_checks=(),
    null_fields=(),
) -> int:
    """Reload a log table. `fk_present_checks` = [(field, ref_model)] - a row whose
    non-null value isn't present in ref_model is SKIPPED (config backup excludes
    files/shares, so cross-system download_log rows reference rows that don't exist
    here and would raise an IntegrityError). `null_fields` are forced to None (stale
    self-refs like email_log.source_log_id that won't survive the id reassignment).
    A person `user_id_map` does not map is detached (the row is dropped when
    `required_user`); returns how many rows that happened to."""
    present: dict[str, set] = {
        field: {r[0] for r in db.query(ref_model.id).all()} for field, ref_model in fk_present_checks
    }
    db.query(model).delete(synchronize_session=False)
    db.flush()
    unmatched = 0
    for row in rows:
        d = dict(row)
        if user_fk and d.get(user_fk) is not None:
            resolved = user_id_map.get(d[user_fk])
            if resolved is None:
                unmatched += 1
                if required_user:
                    continue
            d[user_fk] = resolved
        if any(d.get(field) is not None and d.get(field) not in present[field] for field, _ref in fk_present_checks):
            continue
        for nf in null_fields:
            if nf in d:
                d[nf] = None
        db.add(_build(model, d, skip=frozenset({"id"})))
    db.flush()
    return unmatched


def _preserved_audit_rows(db, *, since_id: int) -> list[dict]:
    """Audit rows a config import must NOT destroy, snapshotted before the
    audit_log wipe in step 7.

    Two classes. Everything written since the import began (``id > since_id``):
    the share-invalidation pass committed in step 1 and every erasure step 5
    performed - the import was erasing the record of its own destruction.
    And every ``user_erased`` row whatever its age: that is what the GDPR
    erasure receipt reads back, and restoring a config backup is not a licence
    to forget that somebody exercised their right (audit 2026-07-30)."""
    rows = (
        db.query(AuditLog)
        .filter(
            or_(
                AuditLog.id > since_id,
                AuditLog.event_type == AuditEventType.user_erased.value,
            )
        )
        .all()
    )
    return [_row_to_dict(r, drop=frozenset({"id"})) for r in rows]


def _reinsert_preserved_audit(db, rows: list[dict]) -> None:
    """Re-add the snapshot after the reload. Deliberately NOT routed through
    _restore_log: these ids are already local, and running them through the
    backup's old->new user map would re-point an actor at whoever happens to
    hold that id in the backup."""
    if not rows:
        return
    existing = {r[0] for r in db.query(User.id).all()}
    # Skip anything the restore has ALREADY put back. A backup that includes
    # `logs` carries the same `user_erased` rows this snapshot preserved, so
    # re-importing an instance's own backup wrote the erasure receipt twice -
    # and again on every later restore. A legal record that reads as two
    # separate erasures for one person is worse than no copy of it (audit #2).
    # `(event_type, target_id, created_at)` identifies an audit row; ids are not
    # comparable across the wipe.
    present = {
        (e, t, c.isoformat() if hasattr(c, "isoformat") else str(c))
        for (e, t, c) in db.query(AuditLog.event_type, AuditLog.target_id, AuditLog.created_at).all()
    }
    for row in rows:
        d = dict(row)
        if d.get("actor_user_id") is not None and d["actor_user_id"] not in existing:
            d["actor_user_id"] = None
        # The snapshot went through `_row_to_dict`, so the stamp is still the
        # encoded `{"__dt__": ...}` - keyed as that, it never met the reloaded
        # row and every restore added the receipt again (audit B6-05).
        created = _dt(d.get("created_at"))
        key = (
            d.get("event_type"),
            d.get("target_id"),
            created.isoformat() if isinstance(created, datetime) else str(created),
        )
        if key in present:
            continue
        present.add(key)
        db.add(_build(AuditLog, d, skip=frozenset({"id"})))
    db.flush()


def _scrub_restored_logs_of_erased(
    db, *, erased: list[int], addresses: dict[int, set[str]], has_users: bool, warnings: list[str]
) -> None:
    """Step 7 may just have put back what the erasure of each `erased` subject
    removed, while their `user_erased` receipt survived to say it was gone.
    Re-apply the erasure's treatment of those tables (audit B6-01) - to every
    tombstone, since it is idempotent and nothing tells which backups are
    clean: the envelope's `created_at` is unprotected, and a backup taken after
    an erasure still carries whatever a logs restore before this fix put back."""
    for subject_id in erased:
        # The address the backup's users carried for them, their email-change
        # history, and wherever their own mail went - without the users
        # category, only the last two.
        found = addresses.get(subject_id, set()) | email_change_history(db, subject_id)
        found.update(
            a for (a,) in db.query(EmailLog.recipient_email).filter(EmailLog.recipient_user_id == subject_id).distinct()
        )
        scrub_subject_logs(
            db,
            subject_id=subject_id,
            addresses={a for a in found if "@" in a and not a.endswith(ERASED_EMAIL_DOMAIN)},
        )
    if erased:
        note = (
            f"the restored logs of the {len(erased)} user(s) erased on this instance were scrubbed "
            "again, as their erasure left them"
        )
        if not has_users:
            note += (
                " - without the backup's users, a sign-in attempt or mail under an "
                "address no restored row ties to them could not be matched"
            )
        warnings.append(note)


def _drop_blob(backend, locator: str) -> None:
    try:
        backend.delete(locator)
    except Exception:
        logger.warning("config import: could not delete the logo blob %s", locator)


def _import_logo(db, logo, *, actor, warnings):
    if not logo or not logo.get("present"):
        return
    from ..database import run_after_rollback
    from .storage_backend import get_storage_backend

    backend = get_storage_backend()

    def _write(b64: str) -> str:
        data = base64.b64decode(b64)
        loc = backend.generate_locator(f"branding-logo-{uuid.uuid4().hex}")
        Path(cfg.TUS_UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cfg.TUS_UPLOAD_DIR, suffix=".logo")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            backend.finalize(tmp, loc)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        # The bytes land before the rows that point at them, and the import can
        # still fail after this: nothing sweeps app_settings locators, so a
        # rollback must take the blob with it (as upload_branding_logo does).
        run_after_rollback(db, partial(_drop_blob, backend, loc))
        return loc

    try:
        if logo.get("original_b64"):
            settings_svc.set_value(
                db,
                key=settings_svc.Keys.BRANDING_LOGO_LOCATOR,
                value=_write(logo["original_b64"]),
                actor=actor,
            )
        if logo.get("png_b64"):
            settings_svc.set_value(
                db,
                key=settings_svc.Keys.BRANDING_LOGO_PNG_LOCATOR,
                value=_write(logo["png_b64"]),
                actor=actor,
            )
    except Exception:
        logger.exception("config import: branding logo restore failed")
        warnings.append("failed to restore branding logo bytes")


def _drop_replaced_logo(db: Session, before: set[str]) -> None:
    """After the import's final commit: delete the logo blobs the settings wipe
    stopped referencing. The unfiltered wipe drops the old locator rows, and the
    backup's own are never restored (`_LOGO_LOCATOR_KEYS`), so every import -
    with a logo or without - left the previous original + PNG on the storage
    backend for good. After the commit, so a failed delete leaks bytes rather
    than losing a logo the import kept."""
    stale = before - {settings_svc.get(db, key) for key in _LOGO_LOCATOR_KEYS}
    if not stale:
        return
    from .storage_backend import get_storage_backend

    backend = get_storage_backend()
    for locator in sorted(stale):
        _drop_blob(backend, locator)


def _purge_user(db, user, *, actor) -> str:
    """Hard-delete where FKs allow (true purge); fall back to anonymise (erasure)
    when transactional references block the delete."""
    # Unlink the bytes of every file that would otherwise be cascade-deleted with
    # the user row (files they uploaded + files under their shares). MariaDB's FK
    # CASCADE drops those rows with NO storage-backend unlink, permanently leaking
    # the bytes (reclaim_orphaned_files can't see cascaded-away rows). hard_delete
    # is idempotent on already-deleted files.
    doomed = (
        db.query(File)
        .outerjoin(Share, File.share_id == Share.id)
        .filter(
            (File.uploaded_by_id == user.id) | (Share.created_by_id == user.id),
            File.state != FileState.deleted,
        )
        .all()
    )
    unlink_failed = False
    for f in doomed:
        try:
            file_svc.hard_delete(
                db,
                file=f,
                reason="user_purged",
                actor_user_id=actor.id,
                allow_quarantined=True,
            )
        except Exception:
            logger.exception("config import: purge byte-unlink failed for file=%s", f.id)
            unlink_failed = True
    if unlink_failed:
        # Deleting the user now would cascade the row of bytes still stored
        # away, and no sweeper walks a row that is gone (audit B6-06). The
        # deferred erasure retries the unlink and reports a second failure.
        return "deferred"
    sp = db.begin_nested()
    try:
        db.delete(user)
        db.flush()
        sp.commit()
        return "deleted"
    except Exception:
        sp.rollback()
    # NOT here. `erase_user` both COMMITS (per file, deliberately - each unlink
    # is irreversible) and calls `db.rollback()` on failure, so running it
    # inside the import's transaction either commits the import early or
    # discards it wholesale. A savepoint does not contain either: SQLAlchemy's
    # `Session.rollback()` unwinds the whole transaction, savepoints included
    # (audit #2 cross-check found this in the savepoint that was supposed to be
    # the fix).
    #
    # Defer it. The caller runs the deferred erasures AFTER the import commits,
    # where erase_user's own transaction semantics are the only ones in play.
    return "deferred"


_USER_FIELD_SKIP = frozenset({"id", "email", "created_by_id", "oidc_provider_id"})


def _user_fields(d: dict) -> dict:
    cols = {c.key: c for c in _columns(User)}
    out: dict[str, Any] = {}
    for k, v in d.items():
        if k in _USER_FIELD_SKIP:
            continue
        col = cols.get(k)
        if col is None:
            continue
        out[k] = _dec(v, col.type)
    return out


_TOPIC_WIDTH = declared_width(UserNotificationTopicPreference.topic)


def _validate_backup_payload(p: dict, actor: User) -> None:
    """Exercise the field coercions apply_backup performs, WITHOUT touching the
    DB, so a malformed-but-parseable backup is rejected with 400 BACKUP_CORRUPT
    BEFORE the irreversible active-share invalidation - instead of wiping every
    share and then 500ing mid-restore (audit M6). Covers the realistic failure
    modes: missing keys, bad role enum, bad notification category/channel, and
    secret/field decode errors on oidc/webhook/totp/webauthn rows."""
    try:
        users = p.get("users", {})
        for d in users.get("users", []):
            if "email" not in d:
                raise ValueError("a user row is missing 'email'")
            _user_fields(d)  # role enum + per-column decodes
        for pref in users.get("user_notification_preferences", []):
            _ = pref["user_id"]
            NotificationCategory(pref["category"])
            NotificationChannel(pref["channel"])
        for pref in users.get("user_notification_topic_preferences", []):
            _ = pref["user_id"]
            # The one free-text column among these rows. Unchecked, a topic that
            # does not fit failed at flush - AFTER every active share had been
            # invalidated, the outcome this function exists to prevent.
            topic = pref["topic"]
            if not isinstance(topic, str) or not 0 < len(topic) <= _TOPIC_WIDTH:
                raise ValueError("a topic preference has an unusable 'topic'")
            NotificationCategory(pref["category"])
            NotificationChannel(pref["channel"])
        for t in users.get("user_totp", []):
            _ = t["user_id"]
            _ingest_secret_totp(t.get("secret"))
        for r in users.get("user_recovery_codes", []):
            _ = (r["user_id"], r["code_hash"])
        # These three were missing, so a backup carrying any of them still
        # produced the wipe-then-500 this function exists to prevent: step 1
        # invalidates every active share and unlinks the files, committed, and
        # THEN step 3 raises KeyError 'client_user_id' (audit #2).
        for c in users.get("client_employee_connections", []):
            _ = (c["client_user_id"], c["employee_user_id"])
        for d in users.get("users", []):
            if not isinstance(d.get("email"), str):
                # ValueError like every other shape complaint here: the import
                # route maps it to one 400, a TypeError would be a 500.
                raise ValueError("a user row's 'email' is not a string")  # noqa: TRY004
        for c in users.get("user_webauthn_credentials", []):
            _build(UserWebAuthnCredential, c, overrides={"user_id": 0}, skip=frozenset({"id", "user_id"}))
        groups = p.get("groups", {})
        for d in groups.get("groups", []):
            _ = (d["id"], d["name"], d["name_normalized"])
        for m in groups.get("group_members", []):
            _ = (m["group_id"], m["user_id"])
        ow = p.get("oidc_webhooks", {})
        for d in ow.get("oidc_providers", []):
            d2 = dict(d)
            _ingest_secret_str(d2.pop("client_secret_encrypted", None))
            _build(
                OIDCProvider,
                d2,
                overrides={
                    "client_secret_encrypted": "",
                    "created_by_id": actor.id,
                    "updated_by_id": actor.id,
                },
            )
        for d in ow.get("webhooks", []):
            d2 = dict(d)
            _ingest_secret_str(d2.pop("secret_encrypted", None))
            _build(Webhook, d2, overrides={"secret_encrypted": "", "created_by_id": actor.id}, skip=frozenset({"id"}))
        # settings_branding and logs are consumed at steps 6-7, i.e. AFTER the
        # irreversible share invalidation has committed. Leaving them unchecked
        # meant a missing `key` raised a bare KeyError there and produced exactly
        # the wipe-then-500 this function exists to prevent (audit 2026-07-30).
        sb = p.get("settings_branding", {})
        for row in sb.get("app_settings", []):
            _ = row["key"]
            if row.get("is_encrypted"):
                # Only a secret is ever stored encrypted. Any other flagged row
                # skipped the preview, the allowlist remap and set_value, while
                # `settings.get` decrypts it all the same: a relay, an update
                # feed or the encryption switch installed unseen.
                if row["key"] not in settings_svc.ENCRYPTED_KEYS:
                    raise ValueError(f"setting {row['key']!r} is marked encrypted but is not a secret")
                _ingest_secret_str(row.get("secret"))
            elif not isinstance(row.get("value"), str):
                # The column is NOT NULL text, and a secret key's value is
                # encrypted on the way in: anything else failed at flush, after
                # the share invalidation.
                raise ValueError(f"setting {row['key']!r} carries no text value")
        for o in sb.get("email_template_overrides", []):
            _build(
                EmailTemplateOverride, o, overrides={"updated_by_id": actor.id}, skip=frozenset({"id", "updated_by_id"})
            )
        logo = sb.get("branding_logo")
        if logo and logo.get("present"):
            for b64_key in ("original_b64", "png_b64"):
                if logo.get(b64_key):
                    base64.b64decode(logo[b64_key], validate=True)
        lg = p.get("logs", {})
        for model, key in (
            (AuditLog, "audit_log"),
            (EmailLog, "email_log"),
            (DownloadLog, "download_log"),
            (LoginAttempt, "login_attempts"),
            (Notification, "notifications"),
        ):
            for d in lg.get(key, []):
                _build(model, d, skip=frozenset({"id"}))
        for pref_row in lg.get("notifications", []):
            NotificationCategory(pref_row["category"])
    except AppError:
        raise
    except (KeyError, ValueError, TypeError) as e:
        raise AppError(
            400,
            "BACKUP_CORRUPT",
            f"Backup payload is malformed and was not applied (nothing changed): {e}",
        ) from e


def _reconcile_after_import(
    db: Session,
    *,
    actor: User,
    request,
    summary: ImportSummary,
    prefix_before_import: int | None,
    imported_oidc: bool,
) -> None:
    """Replay the side effects the raw `AppSetting` writes skipped.

    Best-effort and never raises: the import has already committed, including
    the irreversible share invalidation, so a failure here must be reported
    rather than allowed to unwind anything.
    """
    from . import scan_guard as scan_guard_svc

    # 1. The scan-guard process cache holds the PRE-import snapshot for up to
    #    _CACHE_TTL_SEC. Cheap, and everything below reads the new values.
    try:
        scan_guard_svc.reset_cache()
    except Exception:
        logger.exception("config import: scan-guard cache reset failed")

    # 2. `ip_blocks.network` is a denormalised cache of `network_of()` compared
    #    by STRING EQUALITY, and this table is not part of any backup category -
    #    `config_backup` never exports, wipes or imports it. So an import that
    #    changes the v6 prefix leaves live network blocks stamped under the old
    #    one: escalation evidence stops matching, and because `is_blocked`
    #    matches by CIDR CONTAINMENT the orphaned row keeps denying service
    #    while the admin page shows nothing to release.
    #
    #    Through `scan_guard.release_v6_network_blocks`, the one definition
    #    `update_settings` uses too: only AUTOMATIC IPv6 network rows derive
    #    from the prefix (an IPv4 escalation is always a /24, a manual block's
    #    network is the CIDR the admin typed), and each freed block writes its
    #    own `ip_block_released` row.
    #
    #    Effective values, as `scan_guard.update_settings` compares them: a raw
    #    read is None where no row was ever saved, so a target on the default
    #    skipped the check, and a backup on the default "changed" an explicit
    #    "64" (audit B6-11). None here means the import carried no settings.
    try:
        prefix_now = int(settings_registry.effective(db, settings_svc.Keys.SCAN_GUARD_NETWORK_PREFIX_V6))
        if prefix_before_import is not None and prefix_now != prefix_before_import:
            released = scan_guard_svc.release_v6_network_blocks(
                db,
                actor_id=getattr(actor, "id", None),
                via="config_import_v6_prefix_changed",
                request=request,
            )
            if released:
                db.commit()
                summary.counts["network_blocks_released"] = released
                summary.warnings.append(
                    f"the imported scan-guard IPv6 prefix differs from this "
                    f"instance's, so {released} live network block(s) were "
                    "released - their recorded network no longer matches"
                )
            scan_guard_svc.reset_cache()
    except Exception:
        db.rollback()
        logger.exception("config import: network-block reconciliation failed")
        summary.warnings.append(
            "could not reconcile scan-guard network blocks against the imported "
            "IPv6 prefix; check /admin/ip-blocks for blocks that no longer match"
        )

    # 3. `update_settings` REFUSES an enabled guard with no signals
    #    (SCAN_GUARD_NO_SIGNALS) because it renders as "on" and can never fire -
    #    manufactured assurance. A backup can carry exactly that combination.
    #    Refusing the whole import is not available here (the destructive share
    #    invalidation has already committed), so force it off and say so: an
    #    admin then sees "off" and can fix it deliberately.
    #    Read as the guard reads itself (`get_settings`: a probe-path signal
    #    never saved is ON), and the switch is audited like the form's.
    try:
        guard = scan_guard_svc.get_settings(db)
        if guard["enabled"] and not any(
            guard[k] for k in ("signal_probe_path", "signal_api_404", "signal_auth_failure")
        ):
            settings_svc.set_value(
                db,
                key=settings_svc.Keys.SCAN_GUARD_ENABLED,
                value="false",
                actor=actor,
            )
            record_audit_event(
                db,
                event_type=AuditEventType.scan_guard_settings_changed,
                actor_user_id=getattr(actor, "id", None),
                target_type="settings",
                target_id="scan_guard",
                metadata={"keys": [settings_svc.Keys.SCAN_GUARD_ENABLED], "via": "config_import_no_signals"},
                request=request,
            )
            db.commit()
            scan_guard_svc.reset_cache()
            summary.warnings.append(
                "the imported scan-guard config was enabled with no signals on, "
                "which can never fire; it was turned OFF - re-enable it with at "
                "least one signal at /admin/settings/scan-guard"
            )
    except Exception:
        db.rollback()
        logger.exception("config import: scan-guard signal reconciliation failed")

    # 4. `jwks._cache` is keyed by PROVIDER ID alone with a 1h TTL, and the
    #    OIDC import preserves ids verbatim. Without this, an id reused under a
    #    different issuer verifies ID-token signatures against the PREVIOUS
    #    provider's keys for up to an hour - on the signature path.
    if imported_oidc:
        try:
            from . import oidc as oidc_svc

            oidc_svc.reset_discovery_cache()
        except Exception:
            logger.exception("config import: OIDC cache reset failed")


def apply_backup(db: Session, *, parsed: ParsedBackup, actor: User, request=None) -> ImportSummary:
    # Users whose FK-bound rows mean a plain delete cannot work: erased AFTER
    # the import commits, because erase_user owns its own transaction (see
    # _purge_user).
    deferred_erasures: list[int] = []
    p = parsed.payload
    # Reject a malformed-but-parseable payload up front, BEFORE anything
    # destructive runs - the share invalidation below is irreversible (audit M6).
    _validate_backup_payload(p, actor)
    has_users = "users" in p
    has_groups = "groups" in p
    warnings = list(parsed.warnings)
    summary = ImportSummary(
        dry_run=False,
        secret_mode=parsed.secret_mode,
        categories=parsed.categories,
        version_warning=_version_warning(db, parsed),
        env_snapshot_present="env_snapshot" in p,
    )

    # High-water mark taken before anything destructive: everything the import
    # writes from here on is identified by a larger id and survives the step-7
    # audit_log wipe.
    audit_watermark = db.query(func.max(AuditLog.id)).scalar() or 0
    # Captured before the identity upsert overwrites the actor's row; used by
    # the anti-lockout re-assert below.
    actor_password_hash = actor.password_hash

    # 1. Invalidate ALL active shares in its own committed pass - disk unlink is
    # irreversible and must not sit inside the config transaction.
    inv = share_svc.invalidate_all_active_shares(db, actor=actor, request=request)
    db.commit()
    # Only now, with the rows durable, are the bytes unlinked: a failed commit
    # must not leave shares still marked active over files that are gone.
    from . import file as file_svc

    file_svc.purge_expired_bytes(db, inv["to_purge"], reason="config_restore")
    summary.shares_to_invalidate = inv["expired_shares"]
    summary.files_deleted = inv["deleted_files"]
    # Secrets go the same way, in the same committed pass, for the same reason:
    # every recipient row points at a user or group id the steps below rewrite,
    # so a secret could otherwise open for somebody it was never sent to.
    # Burning destroys the content - nothing to unlink afterwards.
    from . import secret as secret_svc

    summary.secrets_to_burn = secret_svc.revoke_all_active(db, actor=actor, reason="config_import", request=request)
    # Open secret requests too: their targets point at ids rewritten below, and
    # their link tokens are under the instance key the import may replace.
    from . import secret_request as request_svc

    summary.secret_requests_to_cancel = request_svc.cancel_all_open(
        db, actor=actor, reason="config_import", request=request
    )
    db.commit()

    prefix_before_import: int | None = None
    logo_before_import: set[str] = set()
    user_id_map: dict[int, int] = {}
    group_id_map: dict[int, int] = {}

    # 2. Standalone config tables - wipe + reload.
    if "oidc_webhooks" in p:
        ow = p["oidc_webhooks"]
        db.query(OIDCProvider).delete(synchronize_session=False)
        db.flush()
        for row in ow.get("oidc_providers", []):
            d = dict(row)
            secret = _ingest_secret_str(d.pop("client_secret_encrypted", None))
            # The id is deliberately NOT skipped, unlike `Webhook` below.
            # `users.oidc_provider_id` carries the BACKUP's provider id and is
            # matched against `existing_oidc_ids` in step 3, which is read after
            # this loop - so minting fresh UUIDs here would make every backup
            # user's provider id miss, `oidc_pid` fall to None, and every SSO
            # binding be severed silently. Nothing references a webhook's id,
            # which is why that one can skip.
            #
            # Preserving it is what makes `jwks._cache` (keyed by provider id
            # alone, 1h TTL) a hazard, so the post-import reconciliation clears
            # it - see _reconcile_after_import step 4.
            db.add(
                _build(
                    OIDCProvider,
                    d,
                    overrides={
                        "client_secret_encrypted": secret or "",
                        "created_by_id": actor.id,
                        "updated_by_id": actor.id,
                    },
                )
            )
        db.flush()
        db.query(Webhook).delete(synchronize_session=False)
        db.flush()
        for row in ow.get("webhooks", []):
            d = dict(row)
            secret = _ingest_secret_str(d.pop("secret_encrypted", None))
            db.add(
                _build(
                    Webhook,
                    d,
                    overrides={
                        "secret_encrypted": secret or "",
                        "created_by_id": actor.id,
                    },
                    skip=frozenset({"id"}),
                )
            )
        db.flush()
        summary.counts["oidc_providers"] = len(ow.get("oidc_providers", []))
        summary.counts["webhooks"] = len(ow.get("webhooks", []))

    # 3. Identity upsert (users, then groups) with old->new ID remap.
    existing_oidc_ids = {r[0] for r in db.query(OIDCProvider.id).all()}
    # Local subjects erased under Art.17. The upsert below matches on EMAIL, and
    # an erased row's email is the `erased-<id>@erased.invalid` tombstone - so a
    # backup taken BEFORE the erasure matched nothing, INSERTed a fresh row with
    # the subject's original email, display name and password hash, and step 5
    # then purged the tombstone for not being in the backup. The receipt
    # survived (see _preserved_audit_rows, which keeps every `user_erased` row
    # "whatever its age" precisely because "restoring a config backup is not a
    # licence" to lose it) and pointed at a live, log-in-able account.
    #
    # Matched on the id embedded in the tombstone, which is the local user id
    # and is what the backup's own `id` field carries for a backup of THIS
    # instance - the case that actually occurs. A cross-instance restore whose
    # ids happen to collide skips a user it need not have; refusing to
    # resurrect is the safe direction, and the warning names who was skipped.
    erased_local_ids = {u.id for u in db.query(User).all() if is_erased(u)}
    # The address each skipped subject had in the backup: their log rows are
    # keyed by it (step 7).
    erased_addresses: dict[int, set[str]] = {}
    if has_users:
        backup_users = p["users"].get("users", [])
        inserted = updated = skipped_erased = 0
        for d in backup_users:
            bid = d.get("id")
            if bid in erased_local_ids:
                skipped_erased += 1
                erased_addresses.setdefault(bid, set()).add(normalize_email(d["email"]))
                # Deliberately NOT added to user_id_map: every downstream
                # consumer does `user_id_map.get(...)` and skips a None, so the
                # subject's TOTP secret, recovery codes, WebAuthn credentials,
                # notification preferences, group memberships and connections
                # all drop out with them rather than being restored orphaned.
                continue
            email = normalize_email(d["email"])
            oidc_pid = d.get("oidc_provider_id")
            if oidc_pid and oidc_pid not in existing_oidc_ids:
                oidc_pid = None
            fields = _user_fields(d)
            u = db.query(User).filter(User.email == email).one_or_none()
            if u is None:
                u = User(email=email, oidc_provider_id=oidc_pid, **fields)
                db.add(u)
                db.flush()
                inserted += 1
            else:
                for k, v in fields.items():
                    setattr(u, k, v)
                u.oidc_provider_id = oidc_pid
                updated += 1
            user_id_map[bid] = u.id
        # second pass: created_by_id (self-FK)
        for d in backup_users:
            local = user_id_map.get(d.get("id"))
            cby = user_id_map.get(d.get("created_by_id"))
            if local is not None:
                db.query(User).filter(User.id == local).update({"created_by_id": cby}, synchronize_session=False)
        # Never let a restore downgrade or disable the admin performing it - the
        # upsert above may have overwritten their row with the backup's role /
        # is_disabled. Re-assert so they can finish (and repeat) the import and
        # the org isn't locked out of admin (audit L11).
        me = db.query(User).filter(User.id == actor.id).one_or_none()
        if me is not None:
            me.role = UserRole.admin
            me.is_disabled = False
            # Everything else that gates getting back IN. The upsert above
            # overwrites the actor's whole row from the backup, so a backup
            # taken when they had not yet verified their address (or that
            # carries a different password hash, or no TOTP where they now have
            # one enforced) locked the importing admin out of the instance they
            # were mid-restore on - with every other admin already purged.
            # Restoring role without restoring the ability to authenticate was
            # half a guard (audit 2026-07-30).
            me.email_verified = True
            if actor_password_hash:
                me.password_hash = actor_password_hash
            db.flush()
        summary.counts["users_insert"] = inserted
        summary.counts["users_update"] = updated
        if skipped_erased:
            # Say it. A restore that silently comes back short is worse than one
            # that reports what it declined to do - this is the same
            # "drop what cannot be vouched for, and say so" rule the JSON-id
            # remap above already follows.
            summary.counts["users_skipped_erased"] = skipped_erased
            warnings.append(_skipped_erased_warning(skipped_erased))

    if has_groups:
        for d in p["groups"].get("groups", []):
            nn = d["name_normalized"]
            cby = user_id_map.get(d.get("created_by_id")) or actor.id
            g = db.query(Group).filter(Group.name_normalized == nn).one_or_none()
            if g is None:
                g = Group(
                    name=d["name"],
                    name_normalized=nn,
                    description=d.get("description"),
                    # A backup from before the switch existed opens nothing.
                    members_see_uploads=bool(d.get("members_see_uploads")),
                    created_by_id=cby,
                )
                db.add(g)
                db.flush()
            else:
                g.name = d["name"]
                g.description = d.get("description")
                g.members_see_uploads = bool(d.get("members_see_uploads"))
            group_id_map[d["id"]] = g.id
        db.flush()
        # A backup made before the export named members (v2.36.0 and older)
        # carries bare user ids, and without the users category nothing maps
        # them: reloading emptied every group, taking the group allowlists and
        # the 2FA its members are covered by with it. Such a group keeps the
        # members it has here.
        unnamed = (
            set()
            if has_users
            else {
                group_id_map[m["group_id"]]
                for m in p["groups"].get("group_members", [])
                if m["group_id"] in group_id_map and not isinstance(m.get("user_email"), str)
            }
        )
        affected = set(group_id_map.values()) - unnamed
        if affected:
            db.query(GroupMember).filter(GroupMember.group_id.in_(affected)).delete(synchronize_session=False)
            db.flush()
        # Without the users category a member is matched by the email the
        # export recorded, never by a bare id: that number here is somebody
        # else, and membership is what group allowlists and 2FA cover.
        local_by_email = {} if has_users else {e: i for i, e in db.query(User.id, User.email)}
        unmatched_members = 0
        for m in p["groups"].get("group_members", []):
            gid = group_id_map.get(m["group_id"])
            if gid in unnamed:
                continue
            member_email = m.get("user_email")
            uid = (
                user_id_map.get(m["user_id"])
                if has_users
                else (local_by_email.get(member_email) if isinstance(member_email, str) else None)
            )
            if gid is None or uid is None:
                if gid is not None and not has_users:
                    unmatched_members += 1
                continue
            db.add(GroupMember(group_id=gid, user_id=uid, joined_at=_dt(m.get("joined_at"))))
        db.flush()
        summary.counts["groups"] = len(group_id_map)
        if unmatched_members:
            warnings.append(
                f"dropped {unmatched_members} group membership(s): the backup carried no users, "
                "and no account here has the member's email"
            )
        if unnamed:
            warnings.append(
                f"{len(unnamed)} group(s) kept the members they have on this instance: the backup "
                "does not name their members (it was made before the export recorded them) and "
                "carries no users to match them by"
            )

    # 3b. Client<->employee connections. Restore the sticky invite-source rows
    # (remapped) and recompute the derivable shared_group rows from the memberships
    # applied above - neither survives a raw users+groups restore otherwise.
    if has_users:
        db.query(ClientEmployeeConnection).delete(synchronize_session=False)
        db.flush()
        for c in p["users"].get("client_employee_connections", []):
            cid = user_id_map.get(c["client_user_id"])
            eid = user_id_map.get(c["employee_user_id"])
            if cid is None or eid is None:
                continue
            db.add(
                ClientEmployeeConnection(
                    client_user_id=cid,
                    employee_user_id=eid,
                    source=ConnectionSource.invite,
                    created_at=_dt(c.get("created_at")) or utc_now(),
                )
            )
        db.flush()
        for local_uid in set(user_id_map.values()):
            u = db.query(User).filter(User.id == local_uid).one_or_none()
            if u is not None:
                recompute_shared_group_connections_for_user(db, user=u)
        db.flush()

    # 4. User sub-tables (2FA + notification prefs) - delete-for-affected + insert.
    if has_users:
        local_ids = set(user_id_map.values())
        # NOT the importing admin's. Their sessions are revoked at the end of
        # the import, so the very next thing they do is log in - and a DR
        # rebuild restores a backup from the OLD server, whose TOTP secret is on
        # a phone that no longer exists and whose ten recovery-code hashes are
        # equally stale. Their password is preserved (the user upsert keeps it),
        # so they would reach TOTP_REQUIRED against a secret they cannot produce,
        # with every other admin purged or replaced by the backup and no in-app
        # way back: recovery was a `docker compose exec` to delete a row
        # (audit #2).
        local_ids.discard(actor.id)
        if local_ids:
            db.query(UserTOTP).filter(UserTOTP.user_id.in_(local_ids)).delete(synchronize_session=False)
            db.query(UserRecoveryCode).filter(UserRecoveryCode.user_id.in_(local_ids)).delete(synchronize_session=False)
            db.query(UserWebAuthnCredential).filter(UserWebAuthnCredential.user_id.in_(local_ids)).delete(
                synchronize_session=False
            )
            db.flush()
        # Notification preferences are replaced for EVERY mapped user, the
        # importing admin included: they are no way to lock anyone out, and the
        # rows below are inserted for the admin too. Left in place, the
        # admin's own rows collided with the backup's on the primary key and
        # the import failed - whenever the importing admin had ever changed a
        # preference and the backup carried one for the same category.
        mapped_ids = set(user_id_map.values())
        if mapped_ids:
            for model in (UserNotificationPreference, UserNotificationTopicPreference):
                db.query(model).filter(model.user_id.in_(mapped_ids)).delete(synchronize_session=False)
            db.flush()
        for t in p["users"].get("user_totp", []):
            uid = user_id_map.get(t["user_id"])
            if uid == actor.id:
                continue
            sec = _ingest_secret_totp(t.get("secret"))
            if uid is None or sec is None:
                continue
            db.add(
                UserTOTP(
                    user_id=uid,
                    secret_encrypted=sec,
                    enabled_at=_dt(t.get("enabled_at")),
                    last_used_counter=t.get("last_used_counter", 0),
                )
            )
        for r in p["users"].get("user_recovery_codes", []):
            uid = user_id_map.get(r["user_id"])
            if uid is None or uid == actor.id:
                continue
            db.add(
                UserRecoveryCode(
                    user_id=uid,
                    code_hash=r["code_hash"],
                    created_at=_dt(r.get("created_at")) or utc_now(),
                    used_at=_dt(r.get("used_at")),
                )
            )
        for c in p["users"].get("user_webauthn_credentials", []):
            uid = user_id_map.get(c["user_id"])
            if uid is None or uid == actor.id:
                continue
            db.add(_build(UserWebAuthnCredential, c, overrides={"user_id": uid}, skip=frozenset({"id", "user_id"})))
        for pref in p["users"].get("user_notification_preferences", []):
            uid = user_id_map.get(pref["user_id"])
            if uid is None:
                continue
            db.add(
                UserNotificationPreference(
                    user_id=uid,
                    category=NotificationCategory(pref["category"]),
                    channel=NotificationChannel(pref["channel"]),
                )
            )
        # Absent from a backup made before the per-topic choice existed.
        for pref in p["users"].get("user_notification_topic_preferences", []):
            uid = user_id_map.get(pref["user_id"])
            if uid is None:
                continue
            db.add(
                UserNotificationTopicPreference(
                    user_id=uid,
                    category=NotificationCategory(pref["category"]),
                    topic=pref["topic"],
                    channel=NotificationChannel(pref["channel"]),
                )
            )
        db.flush()

    # 5. Purge identities absent from the backup (literal replace).
    if has_users:
        backup_emails = {normalize_email(u["email"]) for u in p["users"].get("users", [])}
        for u in list(db.query(User).all()):
            if u.email in backup_emails:
                continue
            if is_erased(u):
                # The tombstone is the erasure. Purging it because a
                # pre-erasure backup does not mention it would delete the only
                # local evidence that the subject was erased at all.
                continue
            if u.id == actor.id:
                warnings.append(_ACTOR_KEPT_WARNING)
                continue
            # `groups.created_by_id` is ON DELETE CASCADE, so hard-deleting a
            # user takes every group they created with them - including groups
            # this very import restored moments earlier, because group identity
            # is the normalised NAME while ownership is a user id that gets
            # remapped. The import therefore destroyed part of its own result,
            # silently, and only for groups whose creator happened not to be in
            # the backup (audit 2026-07-30). Reassign to the importing admin
            # first: the group is the artefact worth keeping, and its creator
            # is being erased anyway.
            db.query(Group).filter(Group.created_by_id == u.id).update(
                {"created_by_id": actor.id}, synchronize_session=False
            )
            db.flush()
            outcome = _purge_user(db, u, actor=actor)
            if outcome == "deferred":
                deferred_erasures.append(u.id)
                # Committed with the purge below, so an erasure that fails after
                # the import leaves an account nobody can sign in to, not one
                # that only lost its sessions in step 8.
                u.is_disabled = True
            summary.purged_users.append(u.email if outcome == "deleted" else f"{u.email} ({outcome})")
        # Commit the purge on its own, for the same reason step 1 commits the
        # share invalidation: _purge_user unlinks file bytes and decrements the
        # Redis quota counter, and a rollback brings back neither. A failure
        # anywhere in steps 6-8 used to restore the purged users and their file
        # rows while the bytes were already gone, leaving a system whose
        # downloads 500 and whose quota counters under-report until the hourly
        # reconcile. A partially applied REPLACE import is recoverable by
        # re-running it; unlinked bytes are not.
        db.commit()
    if has_groups:
        backup_nn = {g["name_normalized"] for g in p["groups"].get("groups", [])}
        for g in list(db.query(Group).all()):
            if g.name_normalized in backup_nn:
                continue
            db.query(GroupMember).filter(GroupMember.group_id == g.id).delete(synchronize_session=False)
            summary.purged_groups.append(g.name)
            db.delete(g)
        db.flush()

    # 6. app_settings (+ email templates + logo) - wipe + reload, with JSON-ID
    # remap once identities exist.
    if "settings_branding" in p:
        sb = p["settings_branding"]
        db.query(EmailTemplateOverride).delete(synchronize_session=False)
        db.flush()
        # The wipe below is unfiltered, and the reload then SKIPS the transient
        # keys - so they were deleted and never came back. Both consumers
        # default to False, which means an import silently ENDED a maintenance
        # window and lifted the low-disk upload guard, with nothing beyond the
        # generic `config_backup_imported` row to say so; the IMAP cursors reset
        # to zero as well. Skipping them on the way in is right (see below);
        # destroying the LIVE ones was collateral nobody intended.
        #
        # Preserve, don't spare the wipe: keeping the delete unfiltered means a
        # backup-supplied value still cannot land, which is the protection the
        # comment below describes.
        preserved_transient = {
            row.key: (row.value, row.is_encrypted) for row in db.query(AppSetting) if _is_transient(row.key)
        }
        # Read BEFORE the wipe: the post-import reconciliation compares it
        # against what the backup restored, and after this line the old value is
        # gone.
        prefix_before_import = int(settings_registry.effective(db, settings_svc.Keys.SCAN_GUARD_NETWORK_PREFIX_V6))
        encrypting_before = file_encryption.is_enabled(db)
        logo_before_import = {loc for key in _LOGO_LOCATOR_KEYS if (loc := settings_svc.get(db, key))}
        db.query(AppSetting).delete(synchronize_session=False)
        db.flush()
        # `_TRANSIENT_SETTING_KEYS` was applied on EXPORT only, so a backup
        # file that carries those keys - hand-edited, or produced by an older
        # build, or supplied by someone else - planted them verbatim. That
        # includes `maintenance.pending_update`, which the minute drain worker
        # reads and hands straight to release_apply: a config import could
        # therefore trigger a self-update to an attacker-chosen tag, bypassing
        # the `v\d+\.\d+\.\d+` validator that only guards the admin route
        # (audit 2026-07-30). Filter on the way in as well as out.
        skipped_transient = 0
        for row in sb.get("app_settings", []):
            key = row["key"]
            if _is_transient(key) or key in _LOGO_LOCATOR_KEYS:
                # Only a key no export ever wrote is worth a line: the clocks,
                # the release cache and the late keys ride in every backup made
                # before they became transient.
                if key in _LOGO_LOCATOR_KEYS or key in _TRANSIENT_SETTING_KEYS - _LATE_TRANSIENT_KEYS:
                    skipped_transient += 1
                continue
            if row.get("is_encrypted"):
                stored = _ingest_secret_str(row.get("secret"))
                if stored is None:
                    continue
                db.add(
                    AppSetting(
                        key=key,
                        value=stored,
                        is_encrypted=True,
                        updated_at=utc_now(),
                        updated_by_id=actor.id,
                    )
                )
            else:
                val = row.get("value")
                # These keys are privilege ALLOWLISTS - share_approval
                # approvers, public-link creators, API-token minters - and both
                # consumers test bare `user.id in allowed_users` with no role,
                # existence or disabled check. When the identity categories are
                # part of this backup the ids are remapped; when they are NOT
                # (a settings-only restore is a first-class artifact here) they
                # used to be written VERBATIM, so a backup naming user 7 granted
                # those privileges to whoever happens to be id 7 on the target
                # instance. Symmetrically, a group id landing on another local
                # group moves mandatory 2FA off whoever it covered.
                #
                # Same fail-closed rule as _remap_json_ids: an id is mapped by
                # who it IS (the export records the email or group name beside
                # it), never by its number. Drop what cannot be vouched for, and
                # say so - except where a drop is what fails open, the 2FA list
                # (see _remap_by_natural_key).
                if key in _JSON_USER_ID_KEYS:
                    val = (
                        _remap_json_ids(val, user_id_map)
                        if has_users
                        else _remap_by_natural_key(db, key, val, sb=sb, warnings=warnings)
                    )
                elif key in _JSON_GROUP_ID_KEYS:
                    val = (
                        _remap_json_ids(val, group_id_map)
                        if has_groups
                        else _remap_by_natural_key(db, key, val, sb=sb, warnings=warnings)
                    )
                # Through the one writer that knows which keys are secrets: the
                # backup's `is_encrypted: false` on a hand-edited smtp.password
                # stored it in clear, and every later export - "Exclude
                # secrets" included - carried it in clear (audit B6-13).
                settings_svc.set_value(db, key=key, value=val, actor=actor)
        # Put this instance's own runtime state back. Nothing in the backup can
        # reach these - they were filtered above - so this restores exactly what
        # was live before the import, or nothing if it was never set.
        for key, (value, is_encrypted) in preserved_transient.items():
            db.add(
                AppSetting(
                    key=key,
                    value=value,
                    is_encrypted=is_encrypted,
                    updated_at=utc_now(),
                    updated_by_id=actor.id,
                )
            )
        db.flush()
        encrypting_now = file_encryption.is_enabled(db)
        if encrypting_now != encrypting_before:
            # The switch's own route audits every flip; a restore that flips it
            # - a backup from before encryption was on turns it OFF - is the
            # same change (audit B6-08).
            record_audit_event(
                db,
                event_type=AuditEventType.encryption_at_rest_changed,
                actor_user_id=actor.id,
                target_type="settings",
                target_id="encryption",
                metadata={"enabled": encrypting_now, "via": "config_import"},
                request=request,
            )
        for o in sb.get("email_template_overrides", []):
            db.add(
                _build(
                    EmailTemplateOverride,
                    o,
                    overrides={"updated_by_id": actor.id},
                    skip=frozenset({"id", "updated_by_id"}),
                )
            )
        db.flush()
        _import_logo(db, sb.get("branding_logo"), actor=actor, warnings=warnings)
        summary.counts["app_settings"] = len(sb.get("app_settings", []))
        if skipped_transient:
            warnings.append(
                f"skipped {skipped_transient} runtime/transient setting key(s) "
                "carried in the backup (maintenance + IMAP cursors are not portable)"
            )
        summary.counts["email_template_overrides"] = len(sb.get("email_template_overrides", []))

    # 7. Logs - wipe + reload (opt-in).
    if "logs" in p:
        lg = p["logs"]
        # Snapshot BEFORE the wipe: this import's own destruction record plus
        # every erasure receipt (see _preserved_audit_rows).
        preserved_audit = _preserved_audit_rows(db, since_id=audit_watermark)
        # An erased subject is named in these logs by the id their tombstone
        # still carries (step 3 skipped them on it). Their rows go to the
        # tombstone, where the erasure left them, so the scrub below finds them.
        log_user_map = (
            {**user_id_map, **{i: i for i in erased_local_ids}}
            if has_users
            else _log_users_by_email(db, lg, erased=erased_local_ids)
        )
        unmatched = _restore_log(
            db, AuditLog, lg.get("audit_log", []), user_fk=_LOG_USER_FKS["audit_log"], user_id_map=log_user_map
        )
        _reinsert_preserved_audit(db, preserved_audit)
        unmatched += _restore_log(
            db,
            EmailLog,
            lg.get("email_log", []),
            user_fk=_LOG_USER_FKS["email_log"],
            user_id_map=log_user_map,
            null_fields=("source_log_id",),
        )
        unmatched += _restore_log(
            db,
            DownloadLog,
            lg.get("download_log", []),
            user_fk=_LOG_USER_FKS["download_log"],
            user_id_map=log_user_map,
            fk_present_checks=(("file_id", File), ("share_id", Share)),
        )
        _restore_log(db, LoginAttempt, lg.get("login_attempts", []), user_fk=None, user_id_map=log_user_map)
        unmatched += _restore_log(
            db,
            Notification,
            lg.get("notifications", []),
            user_fk=_LOG_USER_FKS["notifications"],
            user_id_map=log_user_map,
            required_user=True,
        )
        if unmatched and not has_users:
            warnings.append(
                f"{unmatched} log row(s) named a person the backup records no email for, or whose email "
                "no account here has: they were kept without the person (their bell notifications dropped)"
            )
        _scrub_restored_logs_of_erased(
            db, erased=sorted(erased_local_ids), addresses=erased_addresses, has_users=has_users, warnings=warnings
        )
        summary.counts["logs"] = _log_counts(lg)

    # 8. Revoke all sessions (identity replaced wholesale).
    if has_users:
        from .jwt_session import revoke_all_user_refresh_tokens

        for (uid,) in db.query(User.id).all():
            summary.sessions_revoked += revoke_all_user_refresh_tokens(db, uid)

    summary.warnings = warnings
    record_audit_event(
        db,
        event_type=AuditEventType.config_backup_imported,
        actor_user_id=actor.id,
        target_type="config_backup",
        target_id=None,
        metadata={
            "categories": parsed.categories,
            "secret_mode": parsed.secret_mode,
            "shares_invalidated": summary.shares_to_invalidate,
            "secrets_burned": summary.secrets_to_burn,
            "secret_requests_cancelled": summary.secret_requests_to_cancel,
            "purged_users": len(summary.purged_users),
            "purged_groups": len(summary.purged_groups),
            "sessions_revoked": summary.sessions_revoked,
            "counts": summary.counts,
        },
        request=request,
    )
    db.commit()
    _drop_replaced_logo(db, logo_before_import)

    # Side effects the direct `db.add(AppSetting(...))` writes above skipped.
    #
    # `apply_backup` is a THIRD raw writer of app_settings, after the admin
    # settings PUT and `/admin/settings/advanced` - and the advanced route was
    # fixed by REFUSING to write `scan_guard.*` at all (`_MANAGED_ELSEWHERE_
    # GROUPS`), which is not available here: an import must restore whatever the
    # backup holds. So the side effects are replayed instead.
    #
    # Same placement and same reasoning as the deferred erasures below: outside
    # the import transaction, so a failure leaves the imported configuration
    # intact and is reported. Nothing here is inside the mid-flight commits.
    _reconcile_after_import(
        db,
        actor=actor,
        request=request,
        summary=summary,
        prefix_before_import=prefix_before_import,
        imported_oidc="oidc_webhooks" in p,
    )

    # Now, outside the import transaction. A failure here leaves the imported
    # configuration intact and is reported rather than silently discarding it.
    for user_id in deferred_erasures:
        target = db.query(User).filter(User.id == user_id).one_or_none()
        if target is None:
            continue
        email = target.email
        try:
            erase_user(db, actor=actor, target=target, request=request)
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("config import: deferred erasure failed for user=%s", user_id)
            reason = exc.code if isinstance(exc, AppError) else type(exc).__name__
            summary.warnings.append(
                f"{email} (user {user_id}) could not be erased after the import ({reason}); the account "
                "is still present, disabled and signed out - erase it from its user page"
            )
            # The response is lost when a long import outlives the proxy's
            # timeout, and a log line is no record: the audit log says that
            # this account was disabled, not erased, and why.
            try:
                record_audit_event(
                    db,
                    event_type=AuditEventType.user_disabled,
                    actor_user_id=actor.id,
                    target_type="user",
                    target_id=user_id,
                    metadata={"changes": {"is_disabled": True}, "via": "config_import", "erasure_failed": reason},
                    request=request,
                )
                db.commit()
            except Exception:
                db.rollback()
                logger.exception("config import: could not record the failed erasure of user=%s", user_id)
    return summary
