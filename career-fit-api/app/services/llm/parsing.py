"""Helpers that read what the provider sent back: body, JSON, headers, usage, error text."""

import json
import math
from typing import Any

import httpx

from app.services.llm.errors import LLMAPIError, LLMResponseError, LLMTruncatedError
from app.services.llm.schemas import CompletionResponse, TokenUsage

MAX_RESPONSE_BYTES = 1024 * 1024  # LLM replies are small; guards against a hostile upstream
_MAX_ERROR_MESSAGE_CHARS = 300


def _reject_json_constant(token: str) -> Any:
    """json.loads parse_constant hook: refuse Infinity/-Infinity/NaN tokens."""
    raise ValueError(f"Rejected non-finite JSON constant: {token}")


def parse_json_strict(text: str) -> Any:
    """Parse JSON refusing the non-standard NaN/Infinity tokens."""
    return json.loads(text, parse_constant=_reject_json_constant)


def parse_retry_after(value: str | None) -> float | None:
    """Read a `retry-after` header given in seconds; None if absent or not a sane number."""
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def parse_usage(raw: Any) -> TokenUsage | None:
    """Build a TokenUsage from the response `usage` object, tolerating odd or missing keys."""
    if not isinstance(raw, dict):
        return None

    def count(key: str) -> int:
        value = raw.get(key)
        valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
        return value if valid else 0

    def seconds(key: str) -> float | None:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return float(value) if math.isfinite(value) and value >= 0 else None

    prompt, completion = count("prompt_tokens"), count("completion_tokens")
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=count("total_tokens") or prompt + completion,
        queue_time=seconds("queue_time"),
        prompt_time=seconds("prompt_time"),
        completion_time=seconds("completion_time"),
        total_time=seconds("total_time"),
    )


def error_message(text: str) -> str:
    """Short provider error text from `type`/`message` only; other body fields are never echoed."""
    try:
        body = parse_json_strict(text)
    except ValueError:
        return "no error details"
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "no error details"
    parts = [str(error[k]) for k in ("type", "message") if isinstance(error.get(k), str)]
    return (": ".join(parts) or "no error details")[:_MAX_ERROR_MESSAGE_CHARS]


def parse_provider_body(text: str, status: int) -> dict[str, Any]:
    """Parse a successful HTTP body as a JSON object or raise LLMAPIError."""
    try:
        body = parse_json_strict(text)
    except ValueError:
        raise LLMAPIError(
            f"Non-JSON response from LLM provider (HTTP {status})", status_code=status
        ) from None
    if not isinstance(body, dict):
        raise LLMAPIError("Unexpected response shape from LLM provider", status_code=status)
    return body


def parse_model_json_object(content: str) -> dict[str, Any]:
    """Parse the model's text as a JSON object or raise LLMResponseError."""
    try:
        parsed = parse_json_strict(content)
    except ValueError:
        raise LLMResponseError("Model output is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise LLMResponseError(
            f"Model output is JSON but not an object (got {type(parsed).__name__})"
        )
    return parsed


async def read_body_capped(response: httpx.Response) -> str:
    """Read a streamed body, failing with LLMAPIError if it passes MAX_RESPONSE_BYTES."""
    declared = response.headers.get("Content-Length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
        raise LLMAPIError(
            f"LLM response declares {declared} bytes, over the {MAX_RESPONSE_BYTES}-byte cap",
            status_code=response.status_code,
        )
    received = 0
    chunks: list[bytes] = []
    async for chunk in response.aiter_bytes():
        received += len(chunk)
        if received > MAX_RESPONSE_BYTES:
            raise LLMAPIError(
                f"LLM response exceeds the {MAX_RESPONSE_BYTES}-byte cap",
                status_code=response.status_code,
            )
        chunks.append(chunk)
    return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")


def parse_completion(body: dict[str, Any]) -> CompletionResponse:
    """Pull text, finish reason and usage out of a chat completion body."""
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    message = choice.get("message") if isinstance(choice, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    if not isinstance(content, str) or not content.strip():
        # Truncation first: a reasoning model can spend the whole budget and return empty text.
        if finish_reason == "length":
            raise LLMTruncatedError()
        raise LLMResponseError("LLM reply has no text content")

    model = body.get("model")
    return CompletionResponse(
        content=content,
        model=model if isinstance(model, str) else None,
        usage=parse_usage(body.get("usage")),
        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
    )
