"""files

Revision ID: 202605020912
Revises: 202605020911
Create Date: 2026-05-02 09:12:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.db_guards import _has_index, _has_table

revision: str = "202605020912"
down_revision: str | None = "202605020911"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "files"):
        op.create_table(
            "files",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("share_id", sa.String(36), nullable=False),
            sa.Column("original_filename", sa.String(512), nullable=False),
            sa.Column("mime_type", sa.String(255), nullable=False, server_default="application/octet-stream"),
            sa.Column("size_bytes", sa.BigInteger(), nullable=False),
            sa.Column("storage_path", sa.String(512), nullable=True),
            sa.Column("sha256_hex", sa.String(64), nullable=True),
            sa.Column("state", sa.String(20), nullable=False, server_default="uploading"),
            sa.Column("uploaded_by_id", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("tus_upload_id", sa.String(64), nullable=True),
            sa.ForeignKeyConstraint(["share_id"], ["shares.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"], ondelete="CASCADE"),
        )
    if not _has_index(bind, "files", "ix_files_share_id"):
        op.create_index("ix_files_share_id", "files", ["share_id"])
    if not _has_index(bind, "files", "ix_files_uploaded_by_id"):
        op.create_index("ix_files_uploaded_by_id", "files", ["uploaded_by_id"])
    if not _has_index(bind, "files", "ix_files_state"):
        op.create_index("ix_files_state", "files", ["state"])
    if not _has_index(bind, "files", "ix_files_sha256_hex"):
        op.create_index("ix_files_sha256_hex", "files", ["sha256_hex"])
    if not _has_index(bind, "files", "ix_files_tus_upload_id"):
        op.create_index("ix_files_tus_upload_id", "files", ["tus_upload_id"])


def downgrade() -> None:
    # drop_table removes these indexes (incl. the FK-backing share_id /
    # uploaded_by_id ones) with the table; dropping a FK-backed index first
    # errors (MySQL 1553).
    op.drop_table("files")
