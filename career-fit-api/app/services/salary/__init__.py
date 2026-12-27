"""Salary intelligence: percentile pay estimate for the jobs of a market slice."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.salary.observations import fetch_salary_values
    from app.services.salary.schemas import SalaryEstimate
    from app.services.salary.service import SalaryService
    from app.services.salary.stats import compute_estimate

__all__ = [
    "SalaryEstimate",
    "SalaryService",
    "compute_estimate",
    "fetch_salary_values",
]

_SUBMODULES = {
    "SalaryEstimate": "schemas",
    "SalaryService": "service",
    "compute_estimate": "stats",
    "fetch_salary_values": "observations",
}


def __getattr__(name: str) -> Any:
    """Lazy re-exports: importing a light submodule (e.g. stats) must not load SQLAlchemy."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_SUBMODULES[name]}"), name)
    globals()[name] = value
    return value
