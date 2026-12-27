"""Skill gaps: market skills the user lacks, ranked and labelled."""

from app.services.market.schemas import SkillFrequency
from app.services.matching.schemas import Level, SkillGapItem
from app.services.matching.skill_match import canonical

HIGH_IMPORTANCE_MIN = 0.6  # frequency >= 0.6 -> "high"
MEDIUM_IMPORTANCE_MIN = 0.25  # frequency >= 0.25 -> "medium", below -> "low"


def importance_for(frequency: float) -> Level:
    """Importance label for a market frequency."""
    if frequency >= HIGH_IMPORTANCE_MIN:
        return "high"
    if frequency >= MEDIUM_IMPORTANCE_MIN:
        return "medium"
    return "low"


def rank_missing(missing: list[SkillFrequency]) -> list[SkillFrequency]:
    """Drop zero-frequency skills, then order by frequency desc and canonical name asc."""
    return sorted(
        (s for s in missing if s.frequency > 0), key=lambda s: (-s.frequency, canonical(s.name))
    )


def build_gaps(ranked_missing: list[SkillFrequency]) -> list[SkillGapItem]:
    """Turn ranked missing skills into gap items (priority == frequency in the MVP)."""
    return [
        SkillGapItem(
            skill=s.name,
            market_frequency=s.frequency,
            importance=importance_for(s.frequency),
            priority=s.frequency,
        )
        for s in ranked_missing
    ]
