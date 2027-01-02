"""Remember which detections were linked automatically."""

import sqlalchemy as sa

from alembic import op

revision = "a3d5c7e9f1b2"
down_revision = "9ef1b0c6ce28"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("detected_books", sa.Column("auto_linked_book_id", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("detected_books", "auto_linked_book_id")
