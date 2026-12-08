"""LLM client: chat completions over HTTP (Groq today). Logs counts, never content."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Any

import httpx

from app.config import get_settings
from app.services.llm.errors import (
    LLMAPIError,
    LLMConfigurationError,
    LLMError,
    LLMResponseError,
    LLMTransientError,
    LLMTruncatedError,
)
from app.services.llm.parsing import (
    error_message,
    parse_completion,
    parse_model_json_object,
    parse_provider_body,
    parse_retry_after,
    read_body_capped,
)
from app.services.llm.retry import MIN_ATTEMPT_SECONDS, RETRYABLE_STATUS_CODES, build_retrying
from app.services.llm.schemas import (
    CompletionResponse,
    LLMMessage,
    StructuredResult,
    TokenUsage,
)

# Errors stay importable from here for code that imported them from the client module.
__all__ = [
    "LLMAPIError",
    "LLMClient",
    "LLMConfigurationError",
    "LLMError",
    "LLMResponseError",
    "LLMTransientError",
    "LLMTruncatedError",
]

logger = logging.getLogger(__name__)


class LLMClient:
    """Sends chat completions to the configured provider, with retries and typed errors.

    Settings and the API key are read at call time, so constructing it never needs
    LLM_API_KEY. Use `async with LLMClient()` or `close()` to release the connection pool.
    Constructor arguments override settings; `transport` and `sleep` are test hooks.
    `total_usage` is a running token sum for monitoring; per-call usage is on each result.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        total_timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._model = model
        self._timeout = timeout
        self._total_timeout = total_timeout
        self._transport = transport
        self._sleep = sleep
        self._client: httpx.AsyncClient | None = None
        self.total_usage = TokenUsage()

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the shared HTTP client, if one was created."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _resolve_api_key(self) -> str:
        """Return the API key or raise LLMConfigurationError (checked per call, not at import)."""
        key = self._api_key if self._api_key is not None else get_settings().LLM_API_KEY
        key = key.strip()
        if not key:
            raise LLMConfigurationError(
                "LLM_API_KEY is not set: add it to .env (free key at https://console.groq.com)"
            )
        return key

    def _get_client(self) -> httpx.AsyncClient:
        """Create the shared AsyncClient on first use."""
        if self._client is None:
            settings = get_settings()
            timeout = self._timeout if self._timeout is not None else settings.LLM_TIMEOUT
            self._client = httpx.AsyncClient(
                base_url=(self._base_url or settings.LLM_BASE_URL).rstrip("/"),
                timeout=timeout,
                transport=self._transport,
            )
        return self._client

    def _request_timeout(self) -> float:
        return self._timeout if self._timeout is not None else get_settings().LLM_TIMEOUT

    def _total_budget(self) -> float:
        if self._total_timeout is not None:
            return self._total_timeout
        return get_settings().LLM_TOTAL_TIMEOUT

    async def complete(
        self,
        messages: list[dict],
        model: str | None = None,
        response_format: dict | None = None,
    ) -> CompletionResponse:
        """Send a chat completion request and return the text with its usage and finish reason.

        Raises:
            LLMConfigurationError: No API key configured.
            LLMTransientError: Rate limit, server error, timeout or network error after retries.
            LLMAPIError: The provider rejected the request (bad key, bad request, ...).
            LLMTruncatedError: Token limit hit and no text at all.
            LLMResponseError: The reply had no usable text content.
        """
        response = await self._chat(messages, model, response_format)
        if response.finish_reason == "length":
            logger.warning("LLM reply was cut off by the token limit (finish_reason=length)")
        return response

    async def structured_output(
        self,
        messages: list[dict],
        schema: dict,
        model: str | None = None,
        schema_name: str = "structured_output",
    ) -> StructuredResult:
        """Send a request using strict JSON-schema mode and return the parsed JSON object.

        Only checks that the reply is a JSON object; validating its content is the caller's job.

        Raises:
            LLMTruncatedError: Reply cut off by the token limit (checked before parsing).
            LLMResponseError: Reply is not a JSON object.
            Plus every error documented on `complete()`.
        """
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "strict": True, "schema": schema},
        }
        response = await self._chat(messages, model, response_format)
        if response.finish_reason == "length":
            raise LLMTruncatedError()
        data = parse_model_json_object(response.content)
        return StructuredResult(data=data, usage=response.usage, model=response.model)

    def _build_payload(
        self, messages: list[dict], model: str | None, response_format: dict | None
    ) -> dict[str, Any]:
        """Build the chat/completions request body from the arguments and settings."""
        settings = get_settings()
        payload: dict[str, Any] = {
            "model": model or self._model or settings.LLM_MODEL,
            "messages": [LLMMessage.model_validate(m).model_dump() for m in messages],
            "temperature": settings.LLM_TEMPERATURE,
            "max_completion_tokens": settings.LLM_MAX_TOKENS,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        return payload

    async def _chat(
        self,
        messages: list[dict],
        model: str | None,
        response_format: dict | None,
    ) -> CompletionResponse:
        """Build the payload, POST it with retries, parse the reply and record usage."""
        api_key = self._resolve_api_key()
        payload = self._build_payload(messages, model, response_format)
        body = await self._post_with_retries(payload, api_key)
        response = parse_completion(body)
        if response.usage is not None:
            self._record_usage(response.usage)
        return response

    async def _post_with_retries(self, payload: dict[str, Any], api_key: str) -> dict[str, Any]:
        """Run `_post_once`, retrying transient failures; re-raises the last error."""
        budget = self._total_budget()
        deadline = time.monotonic() + budget
        async for attempt in build_retrying(budget, self._sleep):
            with attempt:
                return await self._post_once(payload, api_key, deadline)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _post_once(
        self, payload: dict[str, Any], api_key: str, deadline: float
    ) -> dict[str, Any]:
        """One HTTP attempt: returns the parsed JSON body or raises a typed LLMError."""
        response, text = await self._send(payload, api_key, deadline)
        self._raise_for_status(response, text)
        return parse_provider_body(text, response.status_code)

    async def _send(
        self, payload: dict[str, Any], api_key: str, deadline: float
    ) -> tuple[httpx.Response, str]:
        """POST once and return the response with its body text; httpx errors become LLMErrors."""
        client = self._get_client()
        remaining = max(deadline - time.monotonic(), MIN_ATTEMPT_SECONDS)
        try:
            # httpx timeouts are per network operation; this bounds the whole attempt.
            async with asyncio.timeout(min(self._request_timeout(), remaining)):
                async with client.stream(
                    "POST",
                    "/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"},
                ) as response:
                    text = await read_body_capped(response)
        except TimeoutError as exc:
            raise LLMTransientError("LLM request timed out") from exc
        except httpx.TransportError as exc:
            # The message names the exception class, not the URL.
            raise LLMTransientError(f"LLM network error: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise LLMAPIError(f"LLM HTTP client error: {type(exc).__name__}") from exc
        return response, text

    @staticmethod
    def _raise_for_status(response: httpx.Response, text: str) -> None:
        """Raise a transient or API error for retryable and 4xx/5xx statuses; else return."""
        status = response.status_code
        if status in RETRYABLE_STATUS_CODES:
            raise LLMTransientError(
                f"LLM provider transient failure (HTTP {status}): {error_message(text)}",
                status_code=status,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        if status == 401:
            raise LLMAPIError(
                f"LLM provider rejected the API key (HTTP 401): {error_message(text)}",
                status_code=status,
            )
        if status >= 400:
            raise LLMAPIError(
                f"LLM provider error (HTTP {status}): {error_message(text)}", status_code=status
            )

    def _record_usage(self, usage: TokenUsage) -> None:
        """Update the running total and log counts (never content)."""
        self.total_usage = TokenUsage(
            prompt_tokens=self.total_usage.prompt_tokens + usage.prompt_tokens,
            completion_tokens=self.total_usage.completion_tokens + usage.completion_tokens,
            total_tokens=self.total_usage.total_tokens + usage.total_tokens,
        )
        logger.info(
            "LLM call ok: prompt_tokens=%d completion_tokens=%d total_tokens=%d",
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
        )
