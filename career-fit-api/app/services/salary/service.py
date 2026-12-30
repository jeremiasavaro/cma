"""SalaryService: what the jobs in a market slice pay, as percentiles with confidence."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.market.schemas import MarketSlice
from app.services.salary.observations import fetch_salary_values
from app.services.salary.schemas import SalaryEstimate
from app.services.salary.stats import compute_estimate


class SalaryService:
    """Read-only service: estimates salary for the jobs of an already-built market slice."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def estimate(self, market_slice: MarketSlice) -> SalaryEstimate | None:
        """Percentile estimate over the slice's jobs, or None when none publish a salary."""
        job_ids = [job.id for job in market_slice.jobs]
        values = await fetch_salary_values(self._session, job_ids)
        return compute_estimate(values)
