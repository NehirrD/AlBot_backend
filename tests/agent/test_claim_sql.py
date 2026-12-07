"""The claim statement, checked as compiled PostgreSQL SQL (no database needed).

This proves the statement says what we mean. It cannot prove PostgreSQL's
locking behavior under two racing workers; that needs a real database.
"""
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from features.agent.internal.repository import AgentRepository


def _sql(job_id) -> str:
    stmt = AgentRepository.claim_statement(job_id, "host-a:123", 900)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split())


def test_claim_where_clause_allows_only_queued_or_expired_lease():
    job_id = uuid4()
    sql = _sql(job_id)

    where = sql.split(" WHERE ", 1)[1].split(" RETURNING ", 1)[0]
    # SQL gives AND priority over OR, so this reads:
    # id = :id AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
    assert where == (
        f"search_jobs.id = '{job_id}' AND (search_jobs.status = 'queued' "
        "OR search_jobs.status = 'running' AND search_jobs.lease_until < now())"
    )


def test_claim_sets_running_owner_and_lease_and_returns_the_id():
    sql = _sql(uuid4())

    assert sql.startswith("UPDATE search_jobs SET status='running'")
    assert "claimed_by='host-a:123'" in sql
    assert "lease_until=(now() + make_interval(secs=>900.0))" in sql
    assert sql.endswith("RETURNING search_jobs.id")
