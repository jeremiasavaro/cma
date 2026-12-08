"""Typed errors raised by the LLM client."""


class LLMError(Exception):
    """Base class for every error raised by the LLM client."""


class LLMConfigurationError(LLMError):
    """The client cannot run because configuration is missing (e.g. no API key)."""


class LLMAPIError(LLMError):
    """The provider answered with an error, or with an unusable HTTP response."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class LLMTransientError(LLMAPIError):
    """Retryable failure (429/5xx, timeout, network); `retry_after` = seconds the provider asked."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.retry_after = retry_after


class LLMResponseError(LLMError):
    """The HTTP call succeeded but the model's reply is unusable (bad shape, bad JSON, cut off)."""


class LLMTruncatedError(LLMResponseError):
    """The model hit the token limit before finishing its reply."""

    def __init__(self) -> None:
        super().__init__(
            "Model output was cut off by the token limit: raise LLM_MAX_TOKENS "
            "(reasoning models spend part of it on hidden reasoning)"
        )
