"""Expose transcription phase in the dashboard."""

import sqlalchemy as sa

from alembic import op

revision = "ee377fa20782"
down_revision = "56dcf5b94663"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("jobs", sa.Column("phase", sa.String(255)))


def downgrade():
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("phase")
