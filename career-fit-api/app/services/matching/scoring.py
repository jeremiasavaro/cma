"""Market-fit scores: weighted skill coverage and confidence."""

import math

from app.services.market.schemas import SkillFrequency
from app.services.matching.schemas import Level

TOP_GAPS_FOR_POTENTIAL = 5  # realistic learning horizon for the "potential" score
HIGH_CONFIDENCE_MIN_SAMPLE = 100
MEDIUM_CONFIDENCE_MIN_SAMPLE = 30


def coverage(covered: list[SkillFrequency], market: list[SkillFrequency]) -> float:
    """Share of the market's total demand weight held by `covered` (0.0 if the market has none)."""
    total = math.fsum(s.frequency for s in market)
    if total <= 0:
        return 0.0
    return min(1.0, math.fsum(s.frequency for s in covered) / total)  # clamp float error


def potential_score(
    owned: list[SkillFrequency],
    ranked_missing: list[SkillFrequency],
    market: list[SkillFrequency],
) -> float:
    """Coverage if the user closed the top gaps (TOP_GAPS_FOR_POTENTIAL by frequency)."""
    return coverage(owned + ranked_missing[:TOP_GAPS_FOR_POTENTIAL], market)


def confidence_for(sample_size: int, has_data: bool) -> Level:
    """Confidence from the sample size; always "low" when there is no usable market data."""
    if not has_data:
        return "low"
    if sample_size >= HIGH_CONFIDENCE_MIN_SAMPLE:
        return "high"
    if sample_size >= MEDIUM_CONFIDENCE_MIN_SAMPLE:
        return "medium"
    return "low"
