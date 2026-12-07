"""users.oidc_subject: binary collation.

The column declared no collation, so it took the database default,
utf8mb4_unicode_ci: case- and accent-insensitive. OIDC Core says `sub` is
case-sensitive, and the SSO callback looked a sign-in up by (provider, sub) - so
where an IdP's subject is a username or an address, signing up there as `Alice`
and signing in returned the account linked as `alice`.

No data step: subjects are stored verbatim from the IdP, and the change only
makes comparisons stricter, so the composite UNIQUE key it rebuilds cannot
collide - two values equal under utf8mb4_bin were already equal under the
insensitive key. utf8mb4_bin still pads trailing spaces; services/oidc.py
re-checks the subject in Python for that. The downgrade is the direction that
can collide: once two subjects at one provider differ only by case or accent,
the insensitive key refuses to rebuild.

MariaDB only. SQLite (the test harness) compares TEXT in binary already, and the
model carries the collation as a `mysql` variant.

Revision ID: 202612060001
Revises: 202611210001
Create Date: 2026-12-06
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _column_collation

revision = "202612060001"
down_revision = "202611210001"
branch_labels = None
depends_on = None

_BINARY = "utf8mb4_bin"
_PREVIOUS = "utf8mb4_unicode_ci"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    current = _column_collation(bind, "users", "oidc_subject")
    if current is None or current == _BINARY:
        return
    op.alter_column(
        "users",
        "oidc_subject",
        existing_type=sa.String(255),
        type_=sa.String(255, collation=_BINARY),
        existing_nullable=True,
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        return
    if _column_collation(bind, "users", "oidc_subject") != _BINARY:
        return
    op.alter_column(
        "users",
        "oidc_subject",
        existing_type=sa.String(255, collation=_BINARY),
        type_=sa.String(255, collation=_PREVIOUS),
        existing_nullable=True,
    )
