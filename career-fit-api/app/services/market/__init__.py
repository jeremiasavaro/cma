"""Market intelligence: relevant recent jobs and skill demand for a target role."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.market.demand import compute_skill_demand
    from app.services.market.job_search import search_jobs
    from app.services.market.schemas import (
        JobSearchResult,
        MarketCriteria,
        MarketSlice,
        MatchedJob,
        SkillDemand,
        SkillFrequency,
    )
    from app.services.market.service import MarketService

__all__ = [
    "JobSearchResult",
    "MarketCriteria",
    "MarketService",
    "MarketSlice",
    "MatchedJob",
    "SkillDemand",
    "SkillFrequency",
    "compute_skill_demand",
    "search_jobs",
]

_SUBMODULES = {
    "compute_skill_demand": "demand",
    "search_jobs": "job_search",
    "MarketService": "service",
    "JobSearchResult": "schemas",
    "MarketCriteria": "schemas",
    "MarketSlice": "schemas",
    "MatchedJob": "schemas",
    "SkillDemand": "schemas",
    "SkillFrequency": "schemas",
}


def __getattr__(name: str) -> Any:
    """Lazy re-exports: importing a light submodule (e.g. schemas) must not load SQLAlchemy."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_SUBMODULES[name]}"), name)
    globals()[name] = value
    return value
