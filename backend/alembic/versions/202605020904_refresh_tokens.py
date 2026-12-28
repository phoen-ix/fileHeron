"""refresh_tokens

Revision ID: 202605020904
Revises: 202605020903
Create Date: 2026-05-02 09:04:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_index, _has_table

revision: str = "202605020904"
down_revision: str | None = "202605020903"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "refresh_tokens"):
        op.create_table(
            "refresh_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token_hash", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("replaced_by_id", sa.Integer(), nullable=True),
            sa.Column("created_ip", sa.String(45), nullable=True),
            sa.Column("created_ua", sa.String(255), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["replaced_by_id"], ["refresh_tokens.id"], ondelete="SET NULL"),
        )
    if not _has_index(bind, "refresh_tokens", "ix_refresh_tokens_user_id"):
        op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
    if not _has_index(bind, "refresh_tokens", "ix_refresh_tokens_token_hash"):
        op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True)


def downgrade() -> None:
    # drop_table removes the FK-backing user_id index with the table; dropping
    # it explicitly first errors (MySQL 1553).
    op.drop_table("refresh_tokens")
