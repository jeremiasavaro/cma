"""Matching facade: profile + market slice in, market fit and skill gaps out. Pure, no I/O."""

from app.services.cv.schemas import UserProfile
from app.services.market.schemas import MarketSlice
from app.services.matching.gaps import build_gaps, rank_missing
from app.services.matching.schemas import BREAKDOWN_SKILLS, MatchResult, SkillGapItem
from app.services.matching.scoring import confidence_for, coverage, potential_score
from app.services.matching.skill_match import dedupe_market, split_market_skills


def _result(
    market: MarketSlice,
    current: float,
    potential: float,
    gaps: list[SkillGapItem],
    has_data: bool,
) -> MatchResult:
    """Assemble the result; confidence is derived here for every path."""
    return MatchResult(
        current=current,
        potential=potential,
        breakdown={BREAKDOWN_SKILLS: current},
        skill_gaps=gaps,
        confidence=confidence_for(market.sample_size, has_data),
        sample_size=market.sample_size,
        recency_days=market.recency_days,
        since=market.since,
    )


def compute_match(profile: UserProfile, market: MarketSlice) -> MatchResult:
    """Compute current/potential fit and the ranked skill gaps against a market slice."""
    market_skills = dedupe_market(market.demand.skills)
    has_data = market.sample_size > 0 and any(s.frequency > 0 for s in market_skills)
    if not has_data:
        return _result(market, 0.0, 0.0, [], has_data=False)

    owned, missing = split_market_skills((s.name for s in profile.skills), market_skills)
    ranked = rank_missing(missing)
    return _result(
        market,
        coverage(owned, market_skills),
        potential_score(owned, ranked, market_skills),
        build_gaps(ranked),
        has_data=True,
    )
