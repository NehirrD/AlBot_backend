from dataclasses import dataclass, field

from features.agent.internal.fsm import Step


@dataclass
class RunState:
    """Run snapshot: written to agent_runs.context_snapshot and overwritten after every step.
    Only product ids are kept, not the products themselves.
    """

    current_step: Step = Step.PLAN  # resume continues from here
    round: int = 1  # plan round
    filters: dict | None = None  # PLAN output
    product_ids: list[str] = field(default_factory=list)  # products found by COLLECT
    valid_ids: list[str] = field(default_factory=list)  # products that passed VALIDATE
    # RANK output: rank, product_id, score, reason
    recommendations: list[dict] = field(default_factory=list)
    replan_count: int = 0  # number of re-plans done
    tool_call_count: int = 0  # number of tool calls made
    cost_usd: float = 0.0  # LLM cost spent in this run

    def to_dict(self) -> dict:
        return {
            "current_step": self.current_step.value,
            "round": self.round,
            "filters": self.filters,
            "product_ids": self.product_ids,
            "valid_ids": self.valid_ids,
            "recommendations": self.recommendations,
            "replan_count": self.replan_count,
            "tool_call_count": self.tool_call_count,
            "cost_usd": self.cost_usd,
        }

    @classmethod
    def from_dict(cls, raw: dict | None) -> "RunState":
        raw = raw or {}  # a new queued run has an empty snapshot
        return cls(
            current_step=Step(raw.get("current_step", Step.PLAN.value)),
            round=raw.get("round", 1),
            filters=raw.get("filters"),
            product_ids=list(raw.get("product_ids", [])),
            valid_ids=list(raw.get("valid_ids", [])),
            recommendations=list(raw.get("recommendations", [])),
            replan_count=raw.get("replan_count", 0),
            tool_call_count=raw.get("tool_call_count", 0),
            cost_usd=float(raw.get("cost_usd", 0)),
        )
