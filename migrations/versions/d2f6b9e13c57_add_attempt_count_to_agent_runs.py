"""add attempt_count to agent_runs, give queued runs a lease

attempt_count: how many times a worker claimed the run. lease_until now also
covers queued runs: when it passes, the sweep publishes the run again.

Revision ID: d2f6b9e13c57
Revises: c4e8a2d17f93
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'd2f6b9e13c57'
down_revision: Union[str, Sequence[str], None] = 'c4e8a2d17f93'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('agent_runs', sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False))
    # Queued runs had no lease, so the sweep would never find them.
    op.execute("UPDATE agent_runs SET lease_until = now() WHERE status = 'queued' AND lease_until IS NULL")


def downgrade() -> None:
    op.drop_column('agent_runs', 'attempt_count')
