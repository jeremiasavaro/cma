"""LLM access: client, typed errors, prompts and schemas."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.llm.client import LLMClient
    from app.services.llm.errors import (
        LLMAPIError,
        LLMConfigurationError,
        LLMError,
        LLMResponseError,
        LLMTransientError,
        LLMTruncatedError,
    )
    from app.services.llm.schemas import CompletionResponse, StructuredResult, TokenUsage

__all__ = [
    "CompletionResponse",
    "LLMAPIError",
    "LLMClient",
    "LLMConfigurationError",
    "LLMError",
    "LLMResponseError",
    "LLMTransientError",
    "LLMTruncatedError",
    "StructuredResult",
    "TokenUsage",
]

_SUBMODULES = {
    "LLMClient": "client",
    "LLMAPIError": "errors",
    "LLMConfigurationError": "errors",
    "LLMError": "errors",
    "LLMResponseError": "errors",
    "LLMTransientError": "errors",
    "LLMTruncatedError": "errors",
    "CompletionResponse": "schemas",
    "StructuredResult": "schemas",
    "TokenUsage": "schemas",
}


def __getattr__(name: str) -> Any:
    """Lazy re-exports: importing a light submodule (e.g. schemas) must not load the HTTP stack."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_SUBMODULES[name]}"), name)
    globals()[name] = value
    return value
