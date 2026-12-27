"""Pure salary math: percentiles over observed values, confidence by sample size.

No database, no network. See README.md for the rationale behind each rule.
"""

from collections.abc import Sequence
from statistics import quantiles

from app.services.salary.schemas import Level, SalaryEstimate

HIGH_CONFIDENCE_MIN_SAMPLE = 30
MEDIUM_CONFIDENCE_MIN_SAMPLE = 10


def percentiles(values: Sequence[float]) -> tuple[float, float, float]:
    """(p25, median, p75) with linear interpolation; one value yields itself three times."""
    if not values:
        raise ValueError("percentiles() needs at least one value")
    data = sorted(values)
    if len(data) == 1:
        only = float(data[0])
        return (only, only, only)
    p25, median, p75 = quantiles(data, n=4, method="inclusive")
    return (p25, median, p75)


def confidence_for(sample_size: int) -> Level:
    """Confidence from how many jobs actually published a salary."""
    if sample_size >= HIGH_CONFIDENCE_MIN_SAMPLE:
        return "high"
    if sample_size >= MEDIUM_CONFIDENCE_MIN_SAMPLE:
        return "medium"
    return "low"


def compute_estimate(values: Sequence[float]) -> SalaryEstimate | None:
    """Estimate from one value per job; None when there is no usable data (never a $0 salary)."""
    usable = [v for v in values if v > 0]
    if not usable:
        return None
    p25, median, p75 = percentiles(usable)
    return SalaryEstimate(
        p25=p25,
        median=median,
        p75=p75,
        confidence=confidence_for(len(usable)),
        sample_size=len(usable),
    )
