"""users.formality: how a person is addressed where their language has two forms.

German says "Sie" or "du". The interface and the mails mixed both (about 190
texts and every mail said "du", about 80 said "Sie"), also towards a company's
clients. Both forms now exist in full, the instance has a default ("Sie" unless
an admin changes it) and a person may choose their own. That choice is stored
here: `formal`, `informal`, or NULL for "as the instance says".

Beside `users.locale`, not inside it: an older release reads `locale` through an
enum of the values it knows and cannot load a row that holds another, so a
Rollback would have locked out everyone who had picked the new form. A nullable
column the older release never reads is invisible to it.

Revision ID: 202612280001
Revises: 202612270002
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_column

revision = "202612280001"
down_revision = "202612270002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "users", "formality"):
        op.add_column("users", sa.Column("formality", sa.String(8), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if _has_column(bind, "users", "formality"):
        op.drop_column("users", "formality")
