"""Keep explicit BookFusion reader links independent of upload and highlight IDs."""

import sqlalchemy as sa

from alembic import op

revision = "c82d61e5403a"
down_revision = "b7e1c4d2a9f6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bookfusion_progress_links",
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("books.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_book_id", sa.String(255), nullable=False, unique=True),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("abs_id", sa.String(255), nullable=True),
        sa.Column("ebook_filename", sa.String(500), nullable=False),
        sa.Column("ebook_sha256", sa.String(64), nullable=False),
    )


def downgrade():
    op.execute("DELETE FROM states WHERE client_name IN ('bookfusion', 'bookfusion_local')")
    op.execute("DELETE FROM settings WHERE key = 'BOOKFUSION_ACCESS_TOKEN'")
    op.drop_table("bookfusion_progress_links")
