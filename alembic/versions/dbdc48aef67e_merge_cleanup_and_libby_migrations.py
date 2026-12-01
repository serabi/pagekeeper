"""merge cleanup and Libby migrations

Revision ID: dbdc48aef67e
Revises: 41f77ad752da, c8d9e0f1a2b3
Create Date: 2026-12-01 11:44:19.805123

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'dbdc48aef67e'
down_revision: str | Sequence[str] | None = ('41f77ad752da', 'c8d9e0f1a2b3')
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
