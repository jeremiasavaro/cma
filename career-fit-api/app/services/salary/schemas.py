"""Typed output of the salary service (internal model, not the API schema)."""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

Level = Literal["high", "medium", "low"]


class SalaryEstimate(BaseModel):
    """Percentile summary of the salaries observed in a market slice (annual USD)."""

    currency: str = "USD"
    p25: float = Field(..., gt=0)
    median: float = Field(..., gt=0)
    p75: float = Field(..., gt=0)
    confidence: Level
    sample_size: int = Field(..., ge=1, description="Jobs with usable salary data")

    @model_validator(mode="after")
    def _ordered(self) -> "SalaryEstimate":
        """Percentiles must not cross."""
        if not self.p25 <= self.median <= self.p75:
            raise ValueError("percentiles must satisfy p25 <= median <= p75")
        return self
