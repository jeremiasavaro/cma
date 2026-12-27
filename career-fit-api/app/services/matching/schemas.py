"""Output models of the matching service (internal models, not API schemas)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["high", "medium", "low"]
BREAKDOWN_SKILLS = "skills"  # key of the skills component in MatchResult.breakdown


class SkillGapItem(BaseModel):
    """A market skill the user lacks.

    `importance` is a coarse label; `priority` is a number that will later weigh demand by
    learning effort, so the two are separate fields on purpose.
    """

    skill: str
    market_frequency: float = Field(..., ge=0, le=1)
    importance: Level
    priority: float = Field(..., ge=0, le=1)
    # Reserved for the future LLM effort estimate; always None in the MVP.
    estimated_learning_weeks: int | None = None


class MatchResult(BaseModel):
    """Market-fit score, skill gaps and the sample they were computed from."""

    current: float = Field(..., ge=0, le=1, description="Fit today")
    potential: float = Field(..., ge=0, le=1, description="Fit after closing the top gaps")
    breakdown: dict[str, float] = Field(default_factory=dict, description="Score per component")
    skill_gaps: list[SkillGapItem] = Field(default_factory=list)
    confidence: Level
    sample_size: int = Field(..., ge=0)
    recency_days: int = Field(..., ge=1)
    since: datetime
