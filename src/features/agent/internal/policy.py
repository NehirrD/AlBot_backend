"""Loop and budget limits of one agent run.
The orchestrator asks here when the run wants to loop back (VALIDATE -> PLAN).
If a limit is reached it does not go back to PLAN; it goes to RANK with the products it has
and finishes.
"""

from dataclasses import dataclass

from features.agent.internal.run_state import RunState

MAX_REPLANS = 2  # max re-plan rounds
MAX_TOOL_CALLS = 8  # max tool calls per run
MAX_COST_USD = 0.50  # max cost per run - may change!


@dataclass(frozen=True)
class RunPolicy:
    max_replans: int = MAX_REPLANS
    max_tool_calls: int = MAX_TOOL_CALLS
    max_cost_usd: float = MAX_COST_USD

    def replan_blocked(self, state: RunState) -> str | None:
        """Returns the reason if re-planning is not allowed, None if it is allowed."""
        if state.replan_count >= self.max_replans:
            return f"replan limit reached ({self.max_replans})"
        if state.cost_usd >= self.max_cost_usd:
            return f"cost cap reached ({self.max_cost_usd} USD)"
        return None

    def tool_call_blocked(self, state: RunState) -> str | None:
        """Returns the reason if a new tool call is not allowed, None if it is allowed.
        Called by steps that use tools.
        """
        if state.tool_call_count >= self.max_tool_calls:
            return f"tool call limit reached ({self.max_tool_calls})"
        if state.cost_usd >= self.max_cost_usd:
            return f"cost cap reached ({self.max_cost_usd} USD)"
        return None
