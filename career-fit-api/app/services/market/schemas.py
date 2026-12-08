"""Typed inputs and outputs of the market service (internal models, not API schemas)."""

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_TEXT_LEN = 200
MAX_SKILLS = 50
MAX_SKILL_LEN = 100


class MarketCriteria(BaseModel):
    """What the user is targeting: role title plus optional filters (trimmed, size-capped)."""

    # Rejected values are never echoed back in validation errors (they may be user text).
    model_config = ConfigDict(hide_input_in_errors=True)

    role: str = Field(
        ...,
        min_length=1,
        max_length=MAX_TEXT_LEN,
        description="Target role, e.g. 'Backend Engineer'",
    )
    location: str | None = Field(None, max_length=MAX_TEXT_LEN, description="Country or city")
    work_mode: str | None = Field(
        None, max_length=MAX_TEXT_LEN, description="remote, hybrid, onsite"
    )
    skills: list[Annotated[str, Field(max_length=MAX_SKILL_LEN)]] = Field(
        default_factory=list, max_length=MAX_SKILLS, description="Keep jobs requiring any of these"
    )

    @field_validator("role", mode="before")
    @classmethod
    def _strip_role(cls, value: Any) -> Any:
        """Trim the role; whitespace-only becomes empty and fails min_length."""
        return value.strip() if isinstance(value, str) else value

    @field_validator("location", "work_mode", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        """Trim optional filters; blank means 'no filter'."""
        return (value.strip() or None) if isinstance(value, str) else value

    @field_validator("skills", mode="before")
    @classmethod
    def _clean_skills(cls, value: Any) -> Any:
        """Trim skill names and drop blank ones."""
        if not isinstance(value, list):
            return value
        trimmed = [s.strip() if isinstance(s, str) else s for s in value]
        return [s for s in trimmed if s != ""]


class MatchedJob(BaseModel):
    """A job found for the criteria, with its skill names (no ORM objects leak out)."""

    id: int
    title: str
    location: str | None = None
    work_mode: str | None = None
    posted_at: datetime | None = None
    skills: list[str] = Field(default_factory=list)


class JobSearchResult(BaseModel):
    """Search output: the jobs returned, how many matched in total, and the window start."""

    jobs: list[MatchedJob]
    total_count: int = Field(..., ge=0, description="Matches in the window (may exceed len(jobs))")
    since: datetime = Field(..., description="Only jobs seen on/after this moment are considered")
    recency_days: int = Field(..., ge=1, description="Length of the recency window in days")


class SkillFrequency(BaseModel):
    """How many of the sampled jobs ask for one skill."""

    name: str
    job_count: int = Field(..., ge=0)
    frequency: float = Field(..., ge=0, le=1, description="job_count / sample_size")


class SkillDemand(BaseModel):
    """Skill demand over a set of jobs; sample_size is the base of every frequency."""

    sample_size: int = Field(..., ge=0)
    skills: list[SkillFrequency] = Field(default_factory=list)


class MarketSlice(BaseModel):
    """The market view for a target role: matching jobs plus skill demand."""

    criteria: MarketCriteria
    jobs: list[MatchedJob]
    total_matched: int = Field(..., ge=0)
    sample_size: int = Field(..., ge=0, description="Jobs used for the statistics")
    recency_days: int
    since: datetime
    demand: SkillDemand
