"""groups.is_company_inbox and its index are dropped.

The second of the two steps `202612280002` describes. The mark has decided
nothing since v2.41.0, the release before this one stopped mapping the column
and gave it a server default, so the release a Rollback returns to from here
neither reads nor writes it: the column can go.

The index goes first: MariaDB drops it with the column, SQLite refuses to drop
a column an index still names.

Revision ID: 202612280003
Revises: 202612280002
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_column, _has_index

revision = "202612280003"
down_revision = "202612280002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if _has_index(bind, "groups", "ix_groups_is_company_inbox"):
        op.drop_index("ix_groups_is_company_inbox", table_name="groups")
    if _has_column(bind, "groups", "is_company_inbox"):
        op.drop_column("groups", "is_company_inbox")


def downgrade() -> None:
    # The column as `202612280002` left it: NOT NULL with a server default, so
    # the rows that exist get false and the release it belongs to can insert.
    bind = op.get_bind()
    if not _has_column(bind, "groups", "is_company_inbox"):
        op.add_column(
            "groups",
            sa.Column("is_company_inbox", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if not _has_index(bind, "groups", "ix_groups_is_company_inbox"):
        op.create_index("ix_groups_is_company_inbox", "groups", ["is_company_inbox"])
