"""Phase 10 data migration: legacy app_settings.oidc.* rows are pulled into a
"Default (migrated)" provider row, and any users with an oidc_subject get their
oidc_provider_id populated.

Both tests here used to carry a COPY of the migration's steps in the test body
and assert on what the copy had done; the revision itself was never run, so
they passed whatever it did. They now run the revision's own `upgrade()`
against an in-memory SQLite, the way `test_migration_reruns.py` does.
"""

from __future__ import annotations

import importlib.util
import pathlib

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_REVISION = (
    pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions" / "202605020922_phase10_oidc_providers.py"
)

# The schema as the revision before it left it. The composite unique index is
# already there because SQLite cannot ADD CONSTRAINT; the revision asks for it
# by name and skips that step, which leaves the part under test - the data.
_BEFORE = [
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(254), oidc_subject VARCHAR(255),"
    " oidc_provider_id VARCHAR(36))",
    "CREATE UNIQUE INDEX uq_users_provider_subject ON users (oidc_provider_id, oidc_subject)",
    "CREATE INDEX ix_users_oidc_provider_id ON users (oidc_provider_id)",
    "CREATE TABLE app_settings (`key` VARCHAR(120) PRIMARY KEY, value TEXT,"
    " is_encrypted BOOLEAN NOT NULL DEFAULT 0, updated_at DATETIME)",
    "INSERT INTO users (id, email, oidc_subject) VALUES (1, 'legacy@test.local', 'legacy-sub-1')",
    "INSERT INTO users (id, email, oidc_subject) VALUES (2, 'local@test.local', NULL)",
    "INSERT INTO app_settings (`key`, value) VALUES ('site.url', 'https://files.example.org')",
]

_LEGACY_SSO = [
    "INSERT INTO app_settings (`key`, value) VALUES ('oidc.issuer_url', 'https://legacy-idp.example.com')",
    "INSERT INTO app_settings (`key`, value) VALUES ('oidc.client_id', 'legacy-client')",
    "INSERT INTO app_settings (`key`, value, is_encrypted) VALUES ('oidc.client_secret', 'gAAAA-ciphertext', 1)",
]


def _upgraded(setup: list[str]):
    spec = importlib.util.spec_from_file_location("rev_202605020922", _REVISION)
    assert spec and spec.loader
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)

    engine = sa.create_engine("sqlite://")
    conn = engine.connect()
    for statement in setup:
        conn.execute(sa.text(statement))
    conn.commit()
    with Operations.context(MigrationContext.configure(conn)):
        revision.upgrade()
    conn.commit()
    return engine, conn


def _settings(conn) -> dict[str, str]:
    return dict(conn.execute(sa.text("SELECT `key`, value FROM app_settings")).fetchall())


def test_migration_pulls_kv_into_provider():
    engine, conn = _upgraded(_BEFORE + _LEGACY_SSO)
    try:
        [provider] = conn.execute(
            sa.text(
                "SELECT id, name, preset, issuer_url, client_id, client_secret_encrypted, enabled FROM oidc_providers"
            )
        ).fetchall()
        assert tuple(provider[1:]) == (
            "Default (migrated)",
            "custom",
            "https://legacy-idp.example.com",
            "legacy-client",
            # Moved as it was stored: the ciphertext, not a re-encryption.
            "gAAAA-ciphertext",
            1,
        )
        linked = dict(conn.execute(sa.text("SELECT email, oidc_provider_id FROM users")).fetchall())
        assert linked == {"legacy@test.local": provider[0], "local@test.local": None}
        assert _settings(conn) == {"site.url": "https://files.example.org"}, "only the oidc.* rows go"
    finally:
        conn.close()
        engine.dispose()


def test_migration_skips_when_no_legacy_kv():
    engine, conn = _upgraded(_BEFORE)
    try:
        assert conn.execute(sa.text("SELECT COUNT(*) FROM oidc_providers")).scalar() == 0
        assert conn.execute(sa.text("SELECT COUNT(*) FROM users WHERE oidc_provider_id IS NOT NULL")).scalar() == 0
        assert _settings(conn) == {"site.url": "https://files.example.org"}
    finally:
        conn.close()
        engine.dispose()
