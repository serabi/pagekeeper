"""Track the BookFusion source of imported journal highlights."""

import sqlalchemy as sa

from alembic import op

revision = "41f77ad752da"
down_revision = "bb9c0d1e2f3a"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reading_journals", sa.Column("bookfusion_highlight_id", sa.String(255), nullable=True))
    op.create_index(
        "uq_reading_journal_book_bookfusion_highlight", "reading_journals",
        ["book_id", "bookfusion_highlight_id"], unique=True,
    )


def downgrade():
    op.drop_index("uq_reading_journal_book_bookfusion_highlight", table_name="reading_journals")
    op.drop_column("reading_journals", "bookfusion_highlight_id")
