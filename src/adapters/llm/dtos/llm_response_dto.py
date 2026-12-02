from pydantic import BaseModel, Field


class LLMResponseDto(BaseModel):
    content: str
    model: str
    finish_reason: str | None = None

    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
