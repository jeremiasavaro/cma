"""Retry policy for LLM calls: which failures are retried and how long to wait."""

from collections.abc import Awaitable, Callable

from tenacity import (
    AsyncRetrying,
    RetryCallState,
    stop_after_attempt,
    stop_before_delay,
    wait_random_exponential,
)

from app.services.llm.errors import LLMTransientError

MAX_ATTEMPTS = 4
MAX_RETRY_AFTER_SECONDS = 60.0  # A longer retry-after is not waited out: the call fails fast
MIN_ATTEMPT_SECONDS = 1.0  # Floor for the per-attempt timeout when the total budget runs low
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503})

_backoff = wait_random_exponential(multiplier=1, max=30)


def should_retry(retry_state: RetryCallState) -> bool:
    """Retry only transient failures, and not those asking for an unreasonably long wait."""
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if not isinstance(exc, LLMTransientError):
        return False
    return exc.retry_after is None or exc.retry_after <= MAX_RETRY_AFTER_SECONDS


def wait_with_retry_after(retry_state: RetryCallState) -> float:
    """Exponential backoff with jitter, never shorter than the server's retry-after."""
    delay = _backoff(retry_state)
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    if isinstance(exc, LLMTransientError) and exc.retry_after:
        delay = max(delay, exc.retry_after)  # already <= MAX_RETRY_AFTER_SECONDS (should_retry)
    return delay


def build_retrying(budget: float, sleep: Callable[[float], Awaitable[None]]) -> AsyncRetrying:
    """Retrying loop that stops after MAX_ATTEMPTS or when the next wait would pass `budget`."""
    return AsyncRetrying(
        retry=should_retry,
        wait=wait_with_retry_after,
        stop=stop_after_attempt(MAX_ATTEMPTS) | stop_before_delay(budget),
        sleep=sleep,
        reraise=True,
    )
