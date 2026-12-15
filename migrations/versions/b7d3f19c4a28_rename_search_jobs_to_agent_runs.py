"""rename search_jobs to agent_runs (job_id -> run_id, job_status -> run_status)

Revision ID: b7d3f19c4a28
Revises: a1c4e2b7d9f0
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'b7d3f19c4a28'
down_revision: Union[str, Sequence[str], None] = 'a1c4e2b7d9f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES_WITH_JOB_ID = ('context_log', 'agent_steps', 'crawled_pages', 'recommendations', 'search_queries')


def upgrade() -> None:
    op.rename_table('search_jobs', 'agent_runs')
    op.execute("ALTER TYPE job_status RENAME TO run_status")
    for table in TABLES_WITH_JOB_ID:
        op.alter_column(table, 'job_id', new_column_name='run_id')
    op.execute("ALTER TABLE context_log RENAME CONSTRAINT uq_context_log_job_seq TO uq_context_log_run_seq")
    op.execute("ALTER INDEX ix_recommendations_job_rank RENAME TO ix_recommendations_run_rank")
    op.execute("ALTER INDEX search_jobs_pkey RENAME TO agent_runs_pkey")


def downgrade() -> None:
    op.execute("ALTER INDEX agent_runs_pkey RENAME TO search_jobs_pkey")
    op.execute("ALTER INDEX ix_recommendations_run_rank RENAME TO ix_recommendations_job_rank")
    op.execute("ALTER TABLE context_log RENAME CONSTRAINT uq_context_log_run_seq TO uq_context_log_job_seq")
    for table in TABLES_WITH_JOB_ID:
        op.alter_column(table, 'run_id', new_column_name='job_id')
    op.execute("ALTER TYPE run_status RENAME TO job_status")
    op.rename_table('agent_runs', 'search_jobs')