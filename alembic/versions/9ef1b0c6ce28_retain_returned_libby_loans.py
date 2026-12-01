"""Retain matches when a Libby loan is returned."""

import sqlalchemy as sa

from alembic import op

revision = "9ef1b0c6ce28"
down_revision = "ee377fa20782"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("libby_loans", sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.execute("DELETE FROM libby_loans WHERE active = 0")
    op.drop_column("libby_loans", "active")
