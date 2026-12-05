"""
LLM Client - Provider-agnostic abstraction for all LLM calls.

Decouples business logic (CV extraction, skill normalization, etc.) from the
specific LLM provider, so the provider can be swapped later without touching
callers.

Groq contract this client relies on (verified against the official docs):
- POST {LLM_BASE_URL}/chat/completions with "Authorization: Bearer <key>".
- `max_completion_tokens` limits generation (`max_tokens` is deprecated).
- Structured outputs: response_format={"type": "json_schema", ...} with
  "strict": true makes the API guarantee schema-valid JSON.
- Rate limit: HTTP 429 with a `retry-after` header (seconds).
- Errors: {"error": {"message": ..., "type": ...}}.

Transient failures (429, 500, 502, 503, timeouts, network errors) are retried
with exponential backoff + jitter, using `retry-after` as a minimum wait.
Permanent failures (400, 401, ...) are raised immediately.

Privacy: prompts and completions can contain CV text (personal data), so this
module only ever logs model names and token counts.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from types import TracebackType
from typing import Any

import httpx
from llmerr import (
    LLMAPIError,
    LLMConfigurationError,
    LLMResponseError,
    LLMTransientError,
    LLMTruncatedError,
)
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    stop_after_attempt,
    stop_before_delay,
    wait_random_exponential,
)

from app.config import get_settings
from app.services.llm.schemas import (
    CompletionResponse,
    LLMMessage,
    StructuredResult,
    TokenUsage,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
MAX_RESPONSE_BYTES = 1024 * 1024  # LLM replies are small; guards against a hostile upstream
MAX_RETRY_AFTER_SECONDS = 60.0  # A longer retry-after is not waited out: the call fails fast
MIN_ATTEMPT_SECONDS = 1.0  # Floor for the per-attempt timeout when the total budget runs low
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503})
_MAX_ERROR_MESSAGE_CHARS = 300


def _reject_json_constant(token: str) -> Any:
    """json.loads parse_constant hook: refuse Infinity/-Infinity/NaN tokens."""
    raise ValueError(f"Rejected non-finite JSON constant: {token}")


def _parse_json_strict(text: str) -> Any:
    """Parse JSON refusing the non-standard NaN/Infinity tokens."""
    return json.loads(text, parse_constant=_reject_json_constant)


def _parse_retry_after(value: str | None) -> float | None:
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


def _parse_usage(raw: Any) -> TokenUsage | None:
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


def _error_message(text: str) -> str:
    """Extract a short provider error message; never echoes other body fields.

    Groq's 400 "json_validate_failed" body includes `failed_generation` (the
    model's raw output, possibly CV data), so only `message`/`type` are used.
    """
    try:
        body = _parse_json_strict(text)
    except ValueError:
        return "no error details"
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "no error details"
    parts = [str(error[k]) for k in ("type", "message") if isinstance(error.get(k), str)]
    return (": ".join(parts) or "no error details")[:_MAX_ERROR_MESSAGE_CHARS]


_backoff = wait_random_exponential(multiplier=1, max=30)


def _should_retry(retry_state: RetryCallState) -> bool:
    """Retry only transient failures, and not those asking for an unreasonably long wait."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if not isinstance(exc, LLMTransientError):
        return False
    return exc.retry_after is None or exc.retry_after <= MAX_RETRY_AFTER_SECONDS


def _wait_with_retry_after(retry_state: RetryCallState) -> float:
    """Exponential backoff with jitter, never shorter than the server's retry-after."""
    delay = _backoff(retry_state)
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if isinstance(exc, LLMTransientError) and exc.retry_after:
        delay = max(delay, exc.retry_after)  # already <= MAX_RETRY_AFTER_SECONDS (_should_retry)
    return delay


class LLMClient:
    """Provider-agnostic LLM abstraction.

    MVP: targets Groq's OpenAI-compatible chat completions API
    (base URL, API key and model come from app.config.Settings —
    see LLM_PROVIDER, LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TEMPERATURE,
    LLM_MAX_TOKENS, LLM_TIMEOUT, LLM_TOTAL_TIMEOUT).
    Later: swap providers (OpenAI, Anthropic, local models) without touching
    business code.

    The HTTP client is created lazily on first call and reused. Settings and
    the API key are read at call time, so importing or constructing this class
    never requires LLM_API_KEY. Use `async with LLMClient()` or call `close()`
    to release the connection pool.

    Per-call token usage is returned with each result (`CompletionResponse.usage`,
    `StructuredResult.usage`), so concurrent calls never mix up their numbers.
    `total_usage` is only a running sum of token counts for monitoring; do not
    use it to attribute cost to a single request.

    Time budget: each HTTP attempt is limited by LLM_TIMEOUT and the whole call
    (all attempts plus waits) by LLM_TOTAL_TIMEOUT. A 429 whose `retry-after`
    exceeds MAX_RETRY_AFTER_SECONDS is not waited out: it fails immediately.

    Constructor arguments override the settings; `api_key=""` means "no key"
    (it does not fall back to settings). `transport` and `sleep` are test hooks.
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
        """Create the shared AsyncClient on first use (no await in between, so race-free)."""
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
        """Send a chat completion request and return the text response with its metadata.

        Args:
            messages: Chat messages in OpenAI format, e.g. [{"role": "user", "content": "..."}].
            model: Optional model override; defaults to settings.LLM_MODEL.
            response_format: Optional response format hint (e.g. JSON mode).

        Returns:
            CompletionResponse: `.content` is the text, `.usage` the tokens of this call,
            `.finish_reason` is "length" if the reply was cut off (logged as a warning).

        Raises:
            LLMConfigurationError: No API key configured.
            LLMTransientError: Rate limit / server error / timeout / network error that
                persisted after retries, exhausted the total time budget, or came with a
                retry-after longer than MAX_RETRY_AFTER_SECONDS (see `.retry_after`).
            LLMAPIError: The provider rejected the request (bad key, bad request, ...).
            LLMTruncatedError: The token limit was hit and there is no text at all.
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
        """Send a request and parse the response into a dict matching the given JSON schema.

        Uses Groq strict structured outputs: the provider itself guarantees the
        JSON matches `schema` (so every property must be in `required` and every
        object needs `additionalProperties: false`). The client only checks that
        the reply is a JSON object; deeper validation (e.g. Pydantic) belongs to
        the caller, because model output is untrusted.

        Args:
            messages: Chat messages in OpenAI format.
            schema: JSON schema the response must conform to (strict-mode rules).
            model: Optional model override; defaults to settings.LLM_MODEL.
            schema_name: Name sent to the provider for the schema.

        Returns:
            StructuredResult: `.data` is the parsed dict, `.usage` the tokens of this call.

        Raises:
            LLMTruncatedError: Reply was cut off by the token limit (checked first, so an
                empty reply caused by reasoning tokens is reported as truncation).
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
        try:
            parsed = _parse_json_strict(response.content)
        except ValueError:
            raise LLMResponseError("Model output is not valid JSON") from None
        if not isinstance(parsed, dict):
            raise LLMResponseError(
                f"Model output is JSON but not an object (got {type(parsed).__name__})"
            )
        return StructuredResult(data=parsed, usage=response.usage, model=response.model)

    async def _chat(
        self,
        messages: list[dict],
        model: str | None,
        response_format: dict | None,
    ) -> CompletionResponse:
        """Build the payload, POST it with retries, parse and record usage."""
        api_key = self._resolve_api_key()
        settings = get_settings()
        payload: dict[str, Any] = {
            "model": model or self._model or settings.LLM_MODEL,
            "messages": [LLMMessage.model_validate(m).model_dump() for m in messages],
            "temperature": settings.LLM_TEMPERATURE,
            "max_completion_tokens": settings.LLM_MAX_TOKENS,
        }
        if response_format is not None:
            payload["response_format"] = response_format

        body = await self._post_with_retries(payload, api_key)
        response = self._parse_completion(body)
        if response.usage is not None:
            self._record_usage(response.usage)
        return response

    async def _post_with_retries(self, payload: dict[str, Any], api_key: str) -> dict[str, Any]:
        """Run `_post_once`, retrying transient failures; re-raises the last error.

        Stops after MAX_ATTEMPTS, or as soon as waiting for the next attempt would
        reach the total time budget: a retry-after sleep that would overrun the
        budget is not started, the last error is raised instead. Each attempt's own
        timeout is also capped to the time left, so the call stays within about
        the budget (plus at most MIN_ATTEMPT_SECONDS).
        """
        budget = self._total_budget()
        deadline = time.monotonic() + budget
        async for attempt in AsyncRetrying(
            retry=_should_retry,
            wait=_wait_with_retry_after,
            stop=stop_after_attempt(MAX_ATTEMPTS) | stop_before_delay(budget),
            sleep=self._sleep,
            reraise=True,
        ):
            with attempt:
                return await self._post_once(payload, api_key, deadline)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _post_once(
        self, payload: dict[str, Any], api_key: str, deadline: float
    ) -> dict[str, Any]:
        """One HTTP attempt: returns the parsed JSON body or raises a typed error.

        Network failures become LLMTransientError and any other httpx error becomes
        LLMAPIError, so callers only ever see the LLMError taxonomy.
        """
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
                    text = await self._read_body_capped(response)
        except TimeoutError as exc:
            raise LLMTransientError("LLM request timed out") from exc
        except httpx.TransportError as exc:
            # Connect/read/write/pool errors; the message names the class, not the URL.
            raise LLMTransientError(f"LLM network error: {type(exc).__name__}") from exc
        except httpx.HTTPError as exc:
            raise LLMAPIError(f"LLM HTTP client error: {type(exc).__name__}") from exc

        status = response.status_code
        if status in RETRYABLE_STATUS_CODES:
            raise LLMTransientError(
                f"LLM provider transient failure (HTTP {status}): {_error_message(text)}",
                status_code=status,
                retry_after=_parse_retry_after(response.headers.get("retry-after")),
            )
        if status == 401:
            raise LLMAPIError(
                f"LLM provider rejected the API key (HTTP 401): {_error_message(text)}",
                status_code=status,
            )
        if status >= 400:
            raise LLMAPIError(
                f"LLM provider error (HTTP {status}): {_error_message(text)}", status_code=status
            )

        try:
            body = _parse_json_strict(text)
        except ValueError:
            raise LLMAPIError(
                f"Non-JSON response from LLM provider (HTTP {status})", status_code=status
            ) from None
        if not isinstance(body, dict):
            raise LLMAPIError("Unexpected response shape from LLM provider", status_code=status)
        return body

    @staticmethod
    async def _read_body_capped(response: httpx.Response) -> str:
        """Read a streamed body enforcing the MAX_RESPONSE_BYTES budget."""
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

    @staticmethod
    def _parse_completion(body: dict[str, Any]) -> CompletionResponse:
        """Pull text, finish reason and usage out of a chat completion body."""
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        message = choice.get("message") if isinstance(choice, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        if not isinstance(content, str) or not content.strip():
            # Check truncation first: a reasoning model can burn the whole budget on
            # hidden reasoning and return empty content with finish_reason="length".
            if finish_reason == "length":
                raise LLMTruncatedError()
            raise LLMResponseError("LLM reply has no text content")

        model = body.get("model")
        return CompletionResponse(
            content=content,
            model=model if isinstance(model, str) else None,
            usage=_parse_usage(body.get("usage")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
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
