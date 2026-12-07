"""add claimed_by and lease_until to search_jobs

A queue worker claims a job before running it (at-least-once delivery means
the same run may be delivered twice). These two columns record who holds the
claim and until when it is valid.

Revision ID: a1c4e2b7d9f0
Revises: 6e631a3f8caa
Create Date: 2026-12-08 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1c4e2b7d9f0'
down_revision: Union[str, Sequence[str], None] = '6e631a3f8caa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('search_jobs', sa.Column('claimed_by', sa.String(), nullable=True))
    op.add_column('search_jobs', sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('search_jobs', 'lease_until')
    op.drop_column('search_jobs', 'claimed_by')
