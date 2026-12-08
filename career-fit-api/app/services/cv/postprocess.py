"""Cleanup applied to the (untrusted) LLM profile: seniority fallback, size caps, skill merging."""

import logging
from typing import Any

from app.services.cv.normalizer import SkillNormalizer
from app.services.cv.schemas import ALLOWED_SENIORITY, Skill, UserProfile

logger = logging.getLogger(__name__)

DEFAULT_SENIORITY = "mid"

MAX_SKILLS = 50  # mirrors the ingestion cap (_MAX_SKILLS_PER_JOB)
MAX_EXPERIENCE = 30
MAX_EDUCATION = 15
MAX_LIST_ITEMS = 30  # roles, languages, industries, skills_used per job


def coerce_seniority(value: Any) -> str:
    """Return a valid lowercase seniority, or "mid" (with a warning) for anything else."""
    if isinstance(value, str) and value.strip().lower() in ALLOWED_SENIORITY:
        return value.strip().lower()
    logger.warning("LLM returned an invalid seniority; defaulting to %r", DEFAULT_SENIORITY)
    return DEFAULT_SENIORITY


def cap[T](items: list[T], limit: int, label: str) -> list[T]:
    """Truncate `items` to `limit`, logging a warning with counts only (never content)."""
    if len(items) > limit:
        logger.warning("LLM returned %d %s; keeping the first %d", len(items), label, limit)
        return items[:limit]
    return items


def merge_skills(skills: list[Skill]) -> list[Skill]:
    """Drop duplicate skill names (case-insensitive), keeping the largest years_experience."""
    merged: dict[str, Skill] = {}
    for skill in skills:
        if not skill.name:
            continue
        key = skill.name.lower()
        existing = merged.get(key)
        if existing is None:
            merged[key] = skill
        elif (skill.years_experience or 0) > (existing.years_experience or 0):
            existing.years_experience = skill.years_experience
    return list(merged.values())


def dedupe_names(names: list[str]) -> list[str]:
    """Drop blank and case-insensitive duplicate names, keeping order."""
    seen: dict[str, str] = {}
    for name in names:
        if name:
            seen.setdefault(name.lower(), name)
    return list(seen.values())


def cap_profile_lists(profile: UserProfile) -> None:
    """Cap experience, education, roles, languages and industries in place."""
    profile.experience = cap(profile.experience, MAX_EXPERIENCE, "experience entries")
    profile.education = cap(profile.education, MAX_EDUCATION, "education entries")
    profile.roles = cap(profile.roles, MAX_LIST_ITEMS, "roles")
    profile.languages = cap(profile.languages, MAX_LIST_ITEMS, "languages")
    profile.industries = cap(profile.industries, MAX_LIST_ITEMS, "industries")


def normalize_profile_skills(profile: UserProfile, normalizer: SkillNormalizer) -> None:
    """Normalize, merge and cap skills in place (cap last so duplicates cannot crowd others out)."""
    for skill in profile.skills:
        skill.name = normalizer.normalize(skill.name)
    profile.skills = cap(merge_skills(profile.skills), MAX_SKILLS, "skills")
    for record in profile.experience:
        names = dedupe_names(normalizer.normalize_all(record.skills_used))
        record.skills_used = cap(names, MAX_LIST_ITEMS, "skills_used entries")
