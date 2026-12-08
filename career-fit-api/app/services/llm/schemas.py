"""Internal request/response models used by LLMClient (not exposed by the API)."""

from typing import Any

from pydantic import BaseModel, Field


class LLMMessage(BaseModel):
    """A single chat message in the OpenAI-compatible shape {"role": ..., "content": ...}."""

    role: str = Field(..., description="Message role, e.g. 'system', 'user', 'assistant'")
    content: str = Field(..., description="Message text content")


class CompletionRequest(BaseModel):
    """A chat completion request.

    TODO: confirm which fields the endpoint requires vs. optional (e.g. top_p, stop).
    """

    messages: list[LLMMessage]
    model: str | None = None
    response_format: dict[str, Any] | None = None
    temperature: float | None = None  # TODO: confirm default comes from app.config settings
    max_tokens: int | None = None  # TODO: confirm default comes from app.config settings


class TokenUsage(BaseModel):
    """Token counts of one LLM call; the *_time fields (seconds) are Groq extras, else None."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    queue_time: float | None = None
    prompt_time: float | None = None
    completion_time: float | None = None
    total_time: float | None = None


class CompletionResponse(BaseModel):
    """A chat completion reply; `finish_reason` is "length" when the token limit cut it off."""

    content: str
    model: str | None = None
    usage: TokenUsage | None = None
    finish_reason: str | None = None


class StructuredResult(BaseModel):
    """Result of LLMClient.structured_output(): the parsed JSON object plus usage and model."""

    data: dict[str, Any]
    usage: TokenUsage | None = None
    model: str | None = None


class StructuredOutputRequest(BaseModel):
    """A structured-output request: the messages plus the JSON schema the reply must match."""

    messages: list[LLMMessage]
    schema_: dict[str, Any] = Field(
        ..., alias="schema", description="JSON schema the response must match"
    )
    model: str | None = None
