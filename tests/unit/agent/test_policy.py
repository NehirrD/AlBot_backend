from decimal import Decimal

from features.agent.internal.policy import RunPolicy
from features.agent.internal.repository import AgentRepository
from features.agent.internal.run_state import RunState


def test_replan_is_allowed_below_the_limits():
    assert RunPolicy().replan_blocked(RunState(replan_count=1)) is None


def test_replan_is_blocked_at_the_replan_limit():
    assert "replan limit" in RunPolicy().replan_blocked(RunState(replan_count=2))


def test_replan_is_blocked_when_the_cost_cap_is_reached():
    assert "cost cap" in RunPolicy().replan_blocked(RunState(cost_usd=0.50))


def test_tool_call_is_blocked_at_the_tool_limit_and_at_the_cost_cap():
    policy = RunPolicy()
    assert policy.tool_call_blocked(RunState(tool_call_count=7)) is None
    assert "tool call limit" in policy.tool_call_blocked(RunState(tool_call_count=8))
    assert "cost cap" in policy.tool_call_blocked(RunState(cost_usd=1.0))


def test_run_state_keeps_counters_through_the_snapshot():
    state = RunState(replan_count=2, tool_call_count=5, cost_usd=0.12)

    restored = RunState.from_dict(state.to_dict())

    assert (restored.replan_count, restored.tool_call_count, restored.cost_usd) == (2, 5, 0.12)
    assert RunState.from_dict({}).replan_count == 0  # old snapshots have no counters


def test_checkpoint_copies_the_counters_to_the_run_row():
    values = AgentRepository._run_values(
        current_step=None,
        status=None,
        last_error=None,
        finished=False,
        snapshot={"replan_count": 2, "tool_call_count": 5, "cost_usd": 0.12},
    )

    assert values["replan_count"] == 2
    assert values["tool_call_count"] == 5
    assert values["cost_usd"] == Decimal("0.12")
