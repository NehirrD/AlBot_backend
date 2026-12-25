from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.dtos import JsonDecimal
from features.agent.models import Recommendation, RunStatus
from features.catalog.dtos import ProductResponse
from features.catalog.models import Product


# users message: input
class RunRequest(BaseModel):
    query: str


class StartRunRequest(BaseModel):
    """Body of POST /agent/runs (see docs/api-contract.md, "start a run")."""

    message: str
    session_id: UUID | None = None  # None = start a new chat session


class StartRunResponse(BaseModel):
    """202 body of POST /agent/runs: the run is queued, not finished."""

    run_id: UUID
    session_id: UUID
    status: RunStatus


# Responses (users):


class RunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    session_id: UUID
    status: RunStatus
    current_step: str  # plan | collect | validate | research | rank | done | failed
    replan_count: int
    started_at: datetime
    finished_at: datetime | None = None


# recommended product with its rank and the reasen why it was chosen
class RecommendationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    rank: int
    score: JsonDecimal | None = None
    reason: str | None = None  # why this one- text written by the LLM
    product: ProductResponse

    @classmethod
    def from_rows(cls, rec: Recommendation, product: Product) -> "RecommendationResponse":
        return cls(
            rank=rec.rank,
            score=rec.score,
            reason=rec.reason,
            product=ProductResponse.model_validate(product),
        )


# Finished job response with 3 - 5 product list
class RunResultResponse(RunResponse):
    recommendations: list[RecommendationResponse] = []


# Responses (admin only):


# job view w cost and errors
class AdminRunResponse(RunResponse):
    trigger_message_id: UUID | None = None
    tool_call_count: int
    cost_usd: JsonDecimal
    last_error: str | None = None
    updated_at: datetime


class SearchFilters(BaseModel):
    use_case: str = ""
    explanation: str = ""
    keywords: list[str] = []
    min_price: JsonDecimal | None = None
    max_price: JsonDecimal | None = None
    currency: str = "TRY"
    requirements: dict[str, Any] = Field(default_factory=dict)


class RunEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    seq: int
    step: str | None = None
    public_message: str
    created_at: datetime
