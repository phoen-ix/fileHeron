"""groups.members_see_uploads: a client sees another client's upload only where the admin said so.

A client's upload goes to the whole company. Until now every client who shared
ANY group with the uploader also saw it - name, address and files - so one broad
group ("all clients", made to send everyone the same price list) opened every
client's uploads to every other client. The audience is now decided per group:
a client sees a fellow member's upload only through a group whose
`members_see_uploads` is on.

Existing groups start with it OFF: that visibility ends with this migration
until an admin switches it on for the groups meant to work that way.

The column carries a server default, so the previous release - which a Rollback
starts on this schema and whose model does not know the column - can still
insert a group.

Downgrade drops the column; every shared group opens uploads again.

Revision ID: 202612270001
Revises: 202612060001
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_column

revision = "202612270001"
down_revision = "202612060001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "groups", "members_see_uploads"):
        op.add_column(
            "groups",
            sa.Column("members_see_uploads", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "groups", "members_see_uploads"):
        op.drop_column("groups", "members_see_uploads")
