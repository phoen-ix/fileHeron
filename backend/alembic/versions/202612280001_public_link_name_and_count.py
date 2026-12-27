"""public_links: a readable address and a download count.

`slug` - the name a sender may give a link, so that its address reads
`/d/preisliste-2027` beside the random one (which keeps working). Unique: a
name leads to one link. A name whose link has ended is taken over by the next
link that asks for it (`public_link.set_slug` clears it on the old row), so the
index never stands in the way of reuse.

`download_count` - how often the link was downloaded. Only a link with a limit
could say (limit minus remaining); an unlimited one, the usual newsletter
link, showed nothing. Counted from this migration on: earlier downloads of an
unlimited link were never counted anywhere a link could read them.

Both are additive. `download_count` carries a server default and `slug` is
nullable, so the previous release - which a Rollback starts on this schema and
whose model knows neither - can still insert a link.

Each op is guarded SEPARATELY - see `tests/test_migration_reruns.py`.

Revision ID: 202612280001
Revises: 202612270001
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_column, _has_index

revision = "202612280001"
down_revision = "202612270001"
branch_labels = None
depends_on = None

_INDEX = "uq_public_links_slug"


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "public_links", "download_count"):
        op.add_column(
            "public_links",
            sa.Column("download_count", sa.Integer(), nullable=False, server_default="0"),
        )
    if not _has_column(bind, "public_links", "slug"):
        op.add_column("public_links", sa.Column("slug", sa.String(60), nullable=True))
    if not _has_index(bind, "public_links", _INDEX):
        op.create_index(_INDEX, "public_links", ["slug"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_index(bind, "public_links", _INDEX):
        op.drop_index(_INDEX, table_name="public_links")
    if _has_column(bind, "public_links", "slug"):
        op.drop_column("public_links", "slug")
    if _has_column(bind, "public_links", "download_count"):
        op.drop_column("public_links", "download_count")
