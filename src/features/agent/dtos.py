from datetime import datetime
from typing import Any
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field
from core.dtos import JsonDecimal
from features.agent.models import JobStatus
from features.catalog.dtos import ProductResponse

#users message: input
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
    status: JobStatus

# Responses (users):

class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    session_id: UUID
    status: JobStatus
    current_step: str  # plan | collect | validate | research | rank | done | failed
    replan_count: int
    started_at: datetime
    finished_at: datetime | None = None

#recommended product with its rank and the reasen why it was chosen
class RecommendationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    rank: int
    score: JsonDecimal | None = None
    reason: str | None = None  # why this one- text written by the LLM
    product: ProductResponse


#Finished job response with 3 - 5 product list
class JobResultResponse(JobResponse):
    recommendations: list[RecommendationResponse] = []



# Responses (admin only):

#job view w cost and errors
class AdminJobResponse(JobResponse):
    trigger_message_id: UUID | None = None
    tool_call_count: int
    cost_usd: JsonDecimal
    last_error: str | None = None
    updated_at: datetime

#Trace of one agent step
#Helps admins to see why it recommened this product
class AdminAgentStepResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    step_number: int
    step: str
    input_context: dict[str, Any] | None = None  #what the LLM was shown
    output: dict[str, Any] | None = None  #what the LLM answered
    model: str | None = None  #cheap or strong model
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    error: str | None = None
    created_at: datetime


class SearchFilters(BaseModel):
    use_case: str = ""
    explanation: str = ""
    keywords: list[str] = []
    min_price: JsonDecimal | None = None
    max_price: JsonDecimal | None = None
    currency: str = "TRY"
    requirements: dict[str, Any] = Field(default_factory=dict)


class JobEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    seq: int
    step: str | None = None
    public_message: str
    created_at: datetime