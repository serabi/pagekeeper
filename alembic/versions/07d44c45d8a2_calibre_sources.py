"""Keep a Calibre library item attached to the same reading record across revisions."""

import sqlalchemy as sa

from alembic import op

revision = "07d44c45d8a2"
down_revision = "c82d61e5403a"
branch_labels = None
depends_on = None


def upgrade():
    # Early BookFusion installs used this same parent revision with mandatory audio.
    columns = sa.inspect(op.get_bind()).get_columns("bookfusion_progress_links")
    if any(column["name"] == "abs_id" and not column["nullable"] for column in columns):
        with op.batch_alter_table("bookfusion_progress_links") as batch:
            batch.alter_column("abs_id", existing_type=sa.String(255), nullable=True)

    op.add_column("books", sa.Column("calibre_source_id", sa.String(160), nullable=True))
    op.add_column("books", sa.Column("calibre_filename", sa.String(500), nullable=True))
    op.create_index("ix_books_calibre_source_id", "books", ["calibre_source_id"], unique=True)


def downgrade():
    op.drop_index("ix_books_calibre_source_id", table_name="books")
    op.drop_column("books", "calibre_filename")
    op.drop_column("books", "calibre_source_id")
