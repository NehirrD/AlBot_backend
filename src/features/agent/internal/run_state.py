from dataclasses import dataclass, field

from features.agent.internal.fsm import Step


@dataclass
class RunState:
    """Run snapshot: agent_runs.context_snapshot'a yazılır, her adımdan sonra üzerine yazılır.
    Ürünlerin kendisi deği sadece id'leri tutulur.
    """

    current_step: Step = Step.PLAN  # resume buradan devam eder
    round: int = 1  # plan turu
    filters: dict | None = None  # PLAN çıktısı
    product_ids: list[str] = field(default_factory=list)  # COLLECT'in bulduğu ürünler
    valid_ids: list[str] = field(default_factory=list)  # VALIDATE'ten geçenler
    # RANK çıktısı: rank product_id score reason
    recommendations: list[dict] = field(default_factory=list)
    replan_count: int = 0  # yapılan yeniden planlama sayısı
    tool_call_count: int = 0  # yapılan tool çağrısı sayısı
    cost_usd: float = 0.0  # bu run'da harcanan LLM maliyeti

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
        raw = raw or {}  # yeni queued run'da snapshot boş olmalı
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