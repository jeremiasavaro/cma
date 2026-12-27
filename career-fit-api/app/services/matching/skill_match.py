"""Exact (case-insensitive) matching between profile skills and market skills."""

import unicodedata
from collections.abc import Iterable

from app.services.market.schemas import SkillFrequency


def canonical(name: str) -> str:
    """Comparison key: NFKC-normalized, trimmed and case-folded ("" means a blank name)."""
    return unicodedata.normalize("NFKC", name).strip().casefold()


def dedupe_market(market_skills: Iterable[SkillFrequency]) -> list[SkillFrequency]:
    """One entry per canonical name (highest frequency wins, then smaller name); blanks dropped.

    Every score and gap is computed on this view so numerator and denominator stay consistent.
    """
    best: dict[str, SkillFrequency] = {}
    for skill in market_skills:
        key = canonical(skill.name)
        if not key:
            continue
        current = best.get(key)
        if (
            current is None
            or skill.frequency > current.frequency
            or (skill.frequency == current.frequency and skill.name < current.name)
        ):
            best[key] = skill
    return list(best.values())


def split_market_skills(
    user_skills: Iterable[str], market_skills: list[SkillFrequency]
) -> tuple[list[SkillFrequency], list[SkillFrequency]]:
    """Split deduped market skills into (owned, missing). Unmatched/blank user skills: ignored."""
    owned_keys = {canonical(name) for name in user_skills} - {""}
    owned: list[SkillFrequency] = []
    missing: list[SkillFrequency] = []
    for skill in market_skills:
        (owned if canonical(skill.name) in owned_keys else missing).append(skill)
    return owned, missing
