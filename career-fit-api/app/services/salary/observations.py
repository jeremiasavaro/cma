"""The only piece of the salary service that touches the database."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.salary_observation import SalaryObservation

MAX_JOB_IDS = 1000  # mirrors the market service's MAX_JOBS cap
# Ingestion stores amounts annualized but NOT currency-converted (no FX source yet),
# and flags non-annualizable periods with confidence <= 0.5. Only aggregate what is
# actually comparable: USD rows whose period could be annualized.
USABLE_CURRENCY = "USD"
MIN_USABLE_CONFIDENCE = 0.5  # exclusive


def observation_value(
    min_salary: Decimal | None,
    max_salary: Decimal | None,
    median_salary: Decimal | None,
) -> float | None:
    """One number per observation, or None when it is not a real estimate.

    A single bound ("from $80k") is a floor or ceiling, not an estimate, so it is
    unusable even though ingestion copies it into median_salary. With both bounds,
    the median wins and the midpoint is the fallback; a median alone is also usable.
    """
    if (min_salary is None) != (max_salary is None):
        return None
    if median_salary is not None:
        return float(median_salary)
    if min_salary is not None and max_salary is not None:
        return (float(min_salary) + float(max_salary)) / 2
    return None


async def fetch_salary_values(session: AsyncSession, job_ids: Sequence[int]) -> list[float]:
    """One representative annual-USD value per job with usable salary data.

    A job with several observations (one per source) contributes a single value — the
    usable one with the highest confidence, newest on ties — so jobs with more sources
    don't weigh more in the percentiles. Non-positive values are discarded. Ids past
    MAX_JOB_IDS are silently ignored (the market service already caps at the same size).
    """
    if not job_ids:
        return []
    # Column-only select: loading SalaryObservation entities would cascade into Job
    # via its lazy="selectin" relationship.
    rows = await session.execute(
        select(
            SalaryObservation.job_id,
            SalaryObservation.min_salary,
            SalaryObservation.max_salary,
            SalaryObservation.median_salary,
            SalaryObservation.confidence,
            SalaryObservation.updated_at,
        ).where(
            SalaryObservation.job_id.in_(list(job_ids)[:MAX_JOB_IDS]),
            SalaryObservation.currency == USABLE_CURRENCY,
            SalaryObservation.confidence > MIN_USABLE_CONFIDENCE,
        )
    )
    best: dict[int, tuple[float, datetime, float]] = {}
    for job_id, min_s, max_s, median_s, confidence, updated_at in rows:
        value = observation_value(min_s, max_s, median_s)
        if value is None or value <= 0:
            continue
        current = best.get(job_id)
        if current is None or (confidence, updated_at) > (current[0], current[1]):
            best[job_id] = (confidence, updated_at, value)
    return [entry[2] for entry in best.values()]
