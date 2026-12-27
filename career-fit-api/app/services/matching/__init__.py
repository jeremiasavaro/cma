"""Matching: market-fit score and skill gaps from a CV profile and a market slice."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.matching.schemas import MatchResult, SkillGapItem
    from app.services.matching.service import compute_match

__all__ = ["MatchResult", "SkillGapItem", "compute_match"]

_SUBMODULES = {
    "compute_match": "service",
    "MatchResult": "schemas",
    "SkillGapItem": "schemas",
}


def __getattr__(name: str) -> Any:
    """Lazy re-exports, same pattern as cv/llm/market."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_SUBMODULES[name]}"), name)
    globals()[name] = value
    return value
