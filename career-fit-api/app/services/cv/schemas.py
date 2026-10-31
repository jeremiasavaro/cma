"""
CV Schemas - Structured profile extracted from a raw CV.

These are internal service-layer models (not API request/response schemas).
CVExtractor.extract() returns a UserProfile built from these pieces.
"""

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.services.cv.normalizer import strip_control_chars

# Single source of truth for the seniority scale (the LLM schema enum derives from it).
Seniority = Literal["junior", "mid", "senior", "lead"]

# Upper bound for Skill.years_experience. json.loads turns "1e999" into inf without
# calling parse_constant, so the model itself must make sure inf can never get through.
MAX_SKILL_YEARS = 100


def _strip_controls(value: str | list[str] | None) -> str | list[str] | None:
    """Remove control characters from a string, a list of strings, or None."""
    if value is None:
        return None
    if isinstance(value, list):
        return [strip_control_chars(item) for item in value]
    return strip_control_chars(value)


class _CleanStrings(BaseModel):
    """Base for models built from untrusted (LLM) output.

    Every str / list[str] / str | None field is stripped of control characters
    after type validation. JSON "\\u0000" escapes are schema-valid, and
    Postgres (asyncpg) rejects NUL, so cleaning here protects every caller
    that later stores a profile, not just CVExtractor.
    """

    @field_validator("*", mode="after")
    @classmethod
    def _clean_string_fields(cls, value: object) -> object:
        if isinstance(value, str) or value is None:
            return _strip_controls(value)
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return _strip_controls(value)
        return value


class Skill(_CleanStrings):
    """A single normalized skill on a user's profile."""

    name: str = Field(..., description="Canonical skill name from the skills taxonomy")
    years_experience: float | None = Field(
        None,
        ge=0,
        le=MAX_SKILL_YEARS,
        description="Years of experience with this skill, if inferable from the CV",
    )

    @field_validator("years_experience", mode="before")
    @classmethod
    def _out_of_range_years_become_none(cls, value: object) -> object:
        """Degrade to None instead of failing: inf/NaN, negatives and > MAX_SKILL_YEARS.

        One absurd number should not throw away a whole profile (same philosophy as
        the seniority fallback). Non-finite values can therefore never propagate.
        Values that are not numbers at all are left for Pydantic to reject.
        """
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                return value
        is_number = isinstance(value, int | float) and not isinstance(value, bool)
        if is_number and (not math.isfinite(value) or not 0 <= value <= MAX_SKILL_YEARS):
            return None
        return value

    # TODO: confirm whether we need a raw/original name field to keep the
    # unnormalized text the LLM extracted, for debugging normalization quality.


class ExperienceRecord(_CleanStrings):
    """A single work experience entry."""

    company: str
    role: str
    start_date: str | None = Field(None, description="ISO date or free text, e.g. '2021-03'")
    end_date: str | None = Field(None, description="ISO date, free text, or None if current")
    description: str | None = None
    skills_used: list[str] = Field(default_factory=list)
    # TODO: confirm date format/parsing strategy (free text vs. strict ISO) once
    # the extraction prompt is implemented.


class Education(_CleanStrings):
    """A single education entry."""

    institution: str
    degree: str | None = None
    field_of_study: str | None = None
    end_date: str | None = Field(None, description="Graduation date, ISO date or free text")


class UserProfile(_CleanStrings):
    """Structured profile extracted from a CV.

    Produced by CVExtractor.extract() and consumed by downstream services
    (MatchingScorer, SalaryEstimator, RecommendationEngine).
    """

    skills: list[Skill] = Field(default_factory=list)
    experience: list[ExperienceRecord] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    seniority: Seniority
    industries: list[str] = Field(default_factory=list)
    management_experience: bool = False
