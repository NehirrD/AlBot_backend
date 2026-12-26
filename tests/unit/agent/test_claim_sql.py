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


def test_claim_sets_running_owner_and_lease_and_counts_the_attempt():
    sql = _sql(uuid4())

    assert sql.startswith("UPDATE agent_runs SET status='running'")
    assert "claimed_by='host-a:123'" in sql
    assert "lease_until=(now() + make_interval(secs=>900.0))" in sql
    assert "attempt_count=(agent_runs.attempt_count + 1)" in sql
    assert sql.endswith("RETURNING agent_runs.attempt_count")


def test_renew_only_extends_the_lease_of_the_owner():
    run_id = uuid4()
    stmt = AgentRepository.renew_statement(run_id, "host-a:123", 300)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    sql = " ".join(str(compiled).split())

    assert sql.startswith("UPDATE agent_runs SET")
    assert "lease_until=(now() + make_interval(secs=>300.0))" in sql
    assert f"agent_runs.id = '{run_id}'" in sql
    assert "agent_runs.claimed_by = 'host-a:123'" in sql
    # No status check: a heartbeat right after the run finished must not look like a lost claim.
    assert "status =" not in sql
    assert sql.endswith("RETURNING agent_runs.id")


def test_sweep_takes_only_expired_leases_and_skips_locked_rows():
    stmt = AgentRepository.sweep_statement(300)
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    sql = " ".join(str(compiled).split())

    assert sql.startswith(
        "UPDATE agent_runs SET status='queued', updated_at=now(), claimed_by=NULL"
    )
    # A new lease: the other workers' passes, and our next one, leave the run alone.
    assert "lease_until=(now() + make_interval(secs=>300.0))" in sql
    # A NULL lease (run-demo) is not < now(), so it never matches.
    assert "agent_runs.status IN ('queued', 'running') AND agent_runs.lease_until < now()" in sql
    assert "FOR UPDATE SKIP LOCKED" in sql


def test_running_status_clears_an_earlier_failure():
    values = AgentRepository._run_values(
        current_step=None, status=RunStatus.RUNNING, last_error=None, finished=False, snapshot=None
    )

    assert values == {"status": RunStatus.RUNNING, "last_error": None, "finished_at": None}
