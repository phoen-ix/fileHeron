"""groups.is_company_inbox gets a server default; the model stops writing it.

The mark decides nothing since v2.41.0 and is on no page and in no API answer.
It cannot simply be dropped: a Rollback starts the PREVIOUS release's image on
this schema, and that release's `Group` model still selects and writes the
column - with the column gone, no group could be read there.

So the column leaves in two steps. This release stops mapping it; as it is NOT
NULL and had only a Python-side default, the column gets a server default here,
or this release's own INSERT (which no longer names it) would be refused. The
release after this one drops the column and its index: by then the release a
Rollback returns to no longer knows it.

Revision ID: 202612280002
Revises: 202612280001
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_column

revision = "202612280002"
down_revision = "202612280001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "groups", "is_company_inbox"):
        op.alter_column(
            "groups",
            "is_company_inbox",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default=sa.false(),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "groups", "is_company_inbox"):
        op.alter_column(
            "groups",
            "is_company_inbox",
            existing_type=sa.Boolean(),
            existing_nullable=False,
            server_default=None,
        )
