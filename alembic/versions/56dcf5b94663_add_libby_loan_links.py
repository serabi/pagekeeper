"""Store each Libby loan independently of its matched book."""

import sqlalchemy as sa

from alembic import op

revision = "56dcf5b94663"
down_revision = "dbdc48aef67e"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "libby_loans",
        sa.Column("psn_key", sa.String(255), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("books.id", ondelete="SET NULL")),
        sa.Column("journalled_seconds", sa.Integer()),
    )
    op.create_index("ix_libby_loans_book_id", "libby_loans", ["book_id"])
    op.execute("INSERT INTO libby_loans (psn_key, book_id) SELECT libby_psn_key, id FROM books WHERE libby_psn_key IS NOT NULL")


def downgrade():
    op.execute("UPDATE books SET libby_psn_key = NULL")
    op.execute("UPDATE books SET libby_psn_key = (SELECT MIN(psn_key) FROM libby_loans WHERE book_id = books.id)")
    op.drop_table("libby_loans")
