"""Remove Libby loans, matches, positions and settings."""

import sqlalchemy as sa

from alembic import op

revision = "b7e1c4d2a9f6"
down_revision = "a3d5c7e9f1b2"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("DELETE FROM states WHERE client_name = 'libby'")
    op.execute("DELETE FROM pending_suggestions WHERE source IN ('libby_loan', 'libby_hold')")
    op.execute("DELETE FROM settings WHERE key LIKE 'LIBBY%'")
    op.drop_table("libby_loans")
    op.drop_index("ix_books_libby_psn_key", table_name="books")
    op.drop_column("books", "libby_psn_key")


def downgrade():
    op.add_column("books", sa.Column("libby_psn_key", sa.String(255), nullable=True))
    op.create_index("ix_books_libby_psn_key", "books", ["libby_psn_key"], unique=True)
    op.create_table(
        "libby_loans",
        sa.Column("psn_key", sa.String(255), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("books.id", ondelete="SET NULL")),
        sa.Column("journalled_seconds", sa.Integer()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index("ix_libby_loans_book_id", "libby_loans", ["book_id"])
