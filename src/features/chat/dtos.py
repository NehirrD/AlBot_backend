from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from features.agent.dtos import RecommendationResponse
from features.agent.models import RunStatus
from features.chat.models import MessageRole, SessionStatus

# Chat sessions


# user starts a new chat - optional fields
class ChatSessionCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    category_slug: str | None = None


# user archieved the chat or rename it
class ChatSessionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    status: SessionStatus | None = None  # active | archived


# one chat in chat history list
class ChatSessionResponse(BaseModel):
    # from_attributes lets Pydantic read data directly from the ORM object
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    updated_at: datetime


# What the content column of a message holds. The API returns only the text.
class TextContent(BaseModel):
    type: Literal["text"] = "text"
    text: str


# Chat messages


# user sends a message
class ChatMessageCreateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


# answer to a message
class ChatMessageCreateResponse(BaseModel):
    message_id: UUID
    run_id: UUID
    session_id: UUID


# one message in chat
class ChatMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    content: str
    run_id: UUID | None = None
    run_status: RunStatus | None = None
    # Product cards of an assistant message. Empty for user messages.
    recommendations: list[RecommendationResponse] = []
    created_at: datetime


# Live events - pushed to the client over SSE, not a normal response


# A short status update while the job runs
class ProgressEvent(BaseModel):
    seq: int
    step: str | None = None
    replan_round: int
    message: str
    created_at: datetime


# last event of a job
class RunDoneEvent(BaseModel):
    run_id: UUID
    status: RunStatus
    message_id: UUID | None = None
