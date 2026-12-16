"""The claim statement, checked as compiled PostgreSQL SQL (no database needed).

This proves the statement says what we mean. It cannot prove PostgreSQL's
locking behavior under two racing workers; that needs a real database.
"""
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from features.agent.internal.repository import AgentRepository
from features.agent.models import RunStatus


def _sql(run_id) -> str:
    stmt = AgentRepository.claim_statement(run_id, "host-a:123", 900)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split())


def test_claim_where_clause_allows_only_queued_or_expired_lease():
    run_id = uuid4()
    sql = _sql(run_id)

    where = sql.split(" WHERE ", 1)[1].split(" RETURNING ", 1)[0]
    # SQL gives AND priority over OR, so this reads:
    # id = :id AND (status = 'queued' OR (status = 'running' AND lease_until < now()))
    assert where == (
        f"agent_runs.id = '{run_id}' AND (agent_runs.status = 'queued' "
        "OR agent_runs.status = 'running' AND agent_runs.lease_until < now())"
    )


def test_claim_sets_running_owner_and_lease_and_returns_the_id():
    sql = _sql(uuid4())

    assert sql.startswith("UPDATE agent_runs SET status='running'")
    assert "claimed_by='host-a:123'" in sql
    assert "lease_until=(now() + make_interval(secs=>900.0))" in sql
    assert sql.endswith("RETURNING agent_runs.id")

def test_renew_only_extends_the_lease_of_the_owner_of_a_running_run():
    run_id = uuid4()
    stmt = AgentRepository.renew_statement(run_id, "host-a:123", 300)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    sql = " ".join(str(compiled).split())

    assert sql.startswith("UPDATE agent_runs SET")
    assert "lease_until=(now() + make_interval(secs=>300.0))" in sql
    assert f"agent_runs.id = '{run_id}'" in sql
    assert "agent_runs.claimed_by = 'host-a:123'" in sql
    assert "agent_runs.status = 'running'" in sql
    assert sql.endswith("RETURNING agent_runs.id")


def test_running_status_clears_an_earlier_failure():
    values = AgentRepository._run_values(current_step=None, status=RunStatus.RUNNING,
                                         last_error=None, finished=False, snapshot=None)

    assert values == {"status": RunStatus.RUNNING, "last_error": None, "finished_at": None}
