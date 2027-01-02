"""Remember the selected format and outstanding writes on the local Hardcover link."""

import sqlalchemy as sa

from alembic import op

revision = "d30c26be71f4"
down_revision = "07d44c45d8a2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("books", sa.Column("current_read_start_id", sa.Integer()))
    op.add_column("books", sa.Column("hardcover_auto_match_disabled", sa.Boolean()))
    op.add_column("hardcover_details", sa.Column("progress_mode", sa.String(12)))
    op.add_column("hardcover_details", sa.Column("hardcover_user_id", sa.Integer()))
    op.add_column("hardcover_details", sa.Column("pending_link", sa.Boolean()))
    op.add_column("hardcover_details", sa.Column("pending_status_id", sa.Integer()))
    op.add_column("hardcover_details", sa.Column("pending_progress", sa.Float()))
    op.add_column("hardcover_details", sa.Column("pending_completion", sa.JSON(none_as_null=True)))
    op.add_column("hardcover_details", sa.Column("read_conflict", sa.Boolean()))
    op.add_column("hardcover_details", sa.Column("reread_after_id", sa.Integer()))


def downgrade():
    op.drop_column("books", "current_read_start_id")
    op.drop_column("books", "hardcover_auto_match_disabled")
    for name in ("reread_after_id", "read_conflict", "pending_completion", "pending_progress",
                 "pending_status_id", "pending_link", "hardcover_user_id", "progress_mode"):
        op.drop_column("hardcover_details", name)
