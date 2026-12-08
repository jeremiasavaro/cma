"""Market service: one entry point that builds the market slice for a target role."""

from collections.abc import Awaitable, Callable
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.market.demand import compute_skill_demand
from app.services.market.job_search import search_jobs
from app.services.market.schemas import JobSearchResult, MarketCriteria, MarketSlice

SearchFn = Callable[[AsyncSession, MarketCriteria, date | None], Awaitable[JobSearchResult]]


class MarketService:
    """Read-only: composes job search and skill demand; never writes or commits."""

    def __init__(self, session: AsyncSession, search: SearchFn = search_jobs) -> None:
        self.session = session
        self._search = search

    async def get_market_slice(
        self,
        role: str,
        location: str | None = None,
        work_mode: str | None = None,
        skills: list[str] | None = None,
        as_of: date | None = None,
    ) -> MarketSlice:
        """Find recent jobs for the target and compute skill demand over them."""
        criteria = MarketCriteria(
            role=role, location=location, work_mode=work_mode, skills=skills or []
        )
        found = await self._search(self.session, criteria, as_of)
        demand = compute_skill_demand(found.jobs)
        return MarketSlice(
            criteria=criteria,
            jobs=found.jobs,
            total_matched=found.total_count,
            sample_size=demand.sample_size,
            recency_days=found.recency_days,
            since=found.since,
            demand=demand,
        )
