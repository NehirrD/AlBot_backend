"""Bir agent run'ının döngü ve bütçe sınırları.
Orchestrator, run geri döneceği zaman (VALIDATE -> PLAN) buraya sorar.
Sınır dolmuşsa PLAN'a dönmez, elindeki ürünlerle RANK'a geçip işi bitirir.
"""
from dataclasses import dataclass

from features.agent.internal.run_state import RunState

MAX_REPLANS = 2  # max yeniden planlama turu
MAX_TOOL_CALLS = 8  # run başına max tool çağrısı
MAX_COST_USD = 0.50  # run başına max maliyet - değişebilir!


@dataclass(frozen=True)
class RunPolicy:
    max_replans: int = MAX_REPLANS
    max_tool_calls: int = MAX_TOOL_CALLS
    max_cost_usd: float = MAX_COST_USD

    def replan_blocked(self, state: RunState) -> str | None:
        """Yeniden planlama yasaksa nedenini, serbestse None dön"""
        if state.replan_count >= self.max_replans:
            return f"replan limit reached ({self.max_replans})"
        if state.cost_usd >= self.max_cost_usd:
            return f"cost cap reached ({self.max_cost_usd} USD)"
        return None

    def tool_call_blocked(self, state: RunState) -> str | None:
        """Yeni tool çağrısı yasaksa nedenini, serbestse None dön. Tool kullanan adımlar çağırır."""
        if state.tool_call_count >= self.max_tool_calls:
            return f"tool call limit reached ({self.max_tool_calls})"
        if state.cost_usd >= self.max_cost_usd:
            return f"cost cap reached ({self.max_cost_usd} USD)"
        return None