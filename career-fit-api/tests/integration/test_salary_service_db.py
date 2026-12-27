"""Integration tests for the salary service against a real PostgreSQL (throwaway database).

Never touches the app's own database: `career_fit_salary_test` is created on the same
server the app config points to (host, port and credentials come from DATABASE_URL via
app.config; nothing is hardcoded), dropped at the end, and tables are truncated per test.
The module skips cleanly when that server is unreachable.
"""

import asyncio
import socket
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.database import Base
from app.models.job import Job
from app.models.salary_observation import SalaryObservation
from app.services.market.schemas import MarketCriteria, MarketSlice, MatchedJob, SkillDemand
from app.services.salary.observations import fetch_salary_values
from app.services.salary.service import SalaryService

_BASE_URL: URL = make_url(get_settings().DATABASE_URL)
_TEST_DB_NAME = "career_fit_salary_test"
_ADMIN_URL = _BASE_URL.set(database="postgres")
_TEST_DB_URL = _BASE_URL.set(database=_TEST_DB_NAME)
_TABLES = "salary_observations, jobs"


def _postgres_reachable() -> bool:
    """Short-timeout TCP probe so the module can skip without Postgres running."""
    try:
        with socket.create_connection((_BASE_URL.host, _BASE_URL.port or 5432), timeout=1.5):
            return True
    except OSError:
        return False


if not _postgres_reachable():
    pytest.skip(
        f"No PostgreSQL reachable at {_BASE_URL.host}:{_BASE_URL.port} (from DATABASE_URL)",
        allow_module_level=True,
    )


async def _recreate_database() -> None:
    """(Re)create the throwaway database and build the schema from the ORM metadata."""
    admin = create_async_engine(_ADMIN_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_TEST_DB_NAME} WITH (FORCE)"))
            await conn.execute(text(f"CREATE DATABASE {_TEST_DB_NAME}"))
    finally:
        await admin.dispose()

    engine = create_async_engine(_TEST_DB_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            import app.models  # noqa: F401  (registers every model on Base.metadata)

            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


async def _drop_database() -> None:
    admin = create_async_engine(_ADMIN_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_TEST_DB_NAME} WITH (FORCE)"))
    finally:
        await admin.dispose()


@pytest.fixture(scope="session")
def salary_test_db() -> Any:
    """Session-scoped, sync fixture: own event loops via asyncio.run (avoids cross-loop issues)."""
    asyncio.run(_recreate_database())
    yield _TEST_DB_URL
    asyncio.run(_drop_database())


@pytest_asyncio.fixture
async def db_session(salary_test_db: URL) -> Any:
    """A per-test AsyncSession on truncated tables."""
    engine = create_async_engine(salary_test_db, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {_TABLES} RESTART IDENTITY CASCADE"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


NOW = datetime.now(UTC)


async def _seed_job(
    session: AsyncSession, external_id: str, title: str = "Backend Engineer"
) -> int:
    job = Job(external_id=external_id, title=title, posted_at=NOW, last_seen_at=NOW)
    session.add(job)
    await session.flush()
    await session.commit()
    return job.id


async def _seed_observation(
    session: AsyncSession,
    job_id: int,
    *,
    median: float | None = None,
    min_s: float | None = None,
    max_s: float | None = None,
    source: str = "posted",
    confidence: float = 1.0,
    currency: str = "USD",
    updated_at: datetime | None = None,
) -> None:
    obs = SalaryObservation(
        job_id=job_id,
        median_salary=None if median is None else Decimal(median),
        min_salary=None if min_s is None else Decimal(min_s),
        max_salary=None if max_s is None else Decimal(max_s),
        source=source,
        confidence=confidence,
        currency=currency,
    )
    if updated_at is not None:
        obs.updated_at = updated_at
    session.add(obs)
    await session.commit()


def _slice(job_ids: list[int]) -> MarketSlice:
    jobs = [MatchedJob(id=i, title="Backend Engineer") for i in job_ids]
    return MarketSlice(
        criteria=MarketCriteria(role="Backend Engineer"),
        jobs=jobs,
        total_matched=len(jobs),
        sample_size=len(jobs),
        recency_days=30,
        since=NOW - timedelta(days=30),
        demand=SkillDemand(sample_size=len(jobs), skills=[]),
    )


async def test_no_observations_yields_none(db_session: AsyncSession) -> None:
    job_id = await _seed_job(db_session, "j1")

    estimate = await SalaryService(db_session).estimate(_slice([job_id]))

    assert estimate is None


async def test_empty_slice_yields_none(db_session: AsyncSession) -> None:
    estimate = await SalaryService(db_session).estimate(_slice([]))

    assert estimate is None


async def test_single_salary_repeats_across_percentiles(db_session: AsyncSession) -> None:
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(db_session, job_id, median=80_000)

    estimate = await SalaryService(db_session).estimate(_slice([job_id]))

    assert estimate is not None
    assert (estimate.p25, estimate.median, estimate.p75) == (80_000, 80_000, 80_000)
    assert estimate.sample_size == 1
    assert estimate.confidence == "low"


async def test_worked_example_over_five_jobs(db_session: AsyncSession) -> None:
    values = [60_000, 70_000, 80_000, 95_000, 120_000]
    job_ids = []
    for i, value in enumerate(values):
        job_id = await _seed_job(db_session, f"j{i}")
        await _seed_observation(db_session, job_id, median=value)
        job_ids.append(job_id)

    estimate = await SalaryService(db_session).estimate(_slice(job_ids))

    assert estimate is not None
    assert (estimate.p25, estimate.median, estimate.p75) == (70_000, 80_000, 95_000)
    assert estimate.sample_size == 5


async def test_only_requested_jobs_are_counted(db_session: AsyncSession) -> None:
    inside = await _seed_job(db_session, "in")
    outside = await _seed_job(db_session, "out")
    await _seed_observation(db_session, inside, median=80_000)
    await _seed_observation(db_session, outside, median=500_000)

    estimate = await SalaryService(db_session).estimate(_slice([inside]))

    assert estimate is not None
    assert estimate.median == 80_000
    assert estimate.sample_size == 1


async def test_job_with_two_sources_counts_once_keeping_highest_confidence(
    db_session: AsyncSession,
) -> None:
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(db_session, job_id, median=80_000, source="posted", confidence=0.9)
    await _seed_observation(db_session, job_id, median=140_000, source="estimated", confidence=0.4)

    values = await fetch_salary_values(db_session, [job_id])

    assert values == [80_000]


async def test_tied_confidence_prefers_newest_observation(db_session: AsyncSession) -> None:
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(
        db_session,
        job_id,
        median=70_000,
        source="posted",
        confidence=0.8,
        updated_at=NOW - timedelta(days=5),
    )
    await _seed_observation(
        db_session, job_id, median=90_000, source="estimated", confidence=0.8, updated_at=NOW
    )

    values = await fetch_salary_values(db_session, [job_id])

    assert values == [90_000]


async def test_midpoint_used_when_median_missing(db_session: AsyncSession) -> None:
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(db_session, job_id, min_s=80_000, max_s=100_000)

    values = await fetch_salary_values(db_session, [job_id])

    assert values == [90_000]


async def test_single_bound_observation_is_skipped(db_session: AsyncSession) -> None:
    # Shape ingestion actually writes for "from $80k": the bound copied into the median.
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(db_session, job_id, min_s=80_000, median=80_000)

    estimate = await SalaryService(db_session).estimate(_slice([job_id]))

    assert estimate is None


async def test_non_usd_observations_are_excluded(db_session: AsyncSession) -> None:
    # Ingestion annualizes but does not convert currencies (EUR row has confidence 0.6).
    usd = await _seed_job(db_session, "j1")
    eur = await _seed_job(db_session, "j2")
    await _seed_observation(db_session, usd, median=90_000)
    await _seed_observation(db_session, eur, median=6_000_000, currency="EUR", confidence=0.6)

    estimate = await SalaryService(db_session).estimate(_slice([usd, eur]))

    assert estimate is not None
    assert estimate.sample_size == 1
    assert estimate.median == 90_000


async def test_only_non_usd_data_yields_none(db_session: AsyncSession) -> None:
    job_id = await _seed_job(db_session, "j1")
    await _seed_observation(db_session, job_id, median=90_000, currency="EUR", confidence=0.6)

    estimate = await SalaryService(db_session).estimate(_slice([job_id]))

    assert estimate is None


async def test_unknown_period_low_confidence_is_excluded(db_session: AsyncSession) -> None:
    # The normalizer stores unknown periods as-is with confidence capped at 0.5.
    fortnightly = await _seed_job(db_session, "j1")
    healthy = await _seed_job(db_session, "j2")
    await _seed_observation(db_session, fortnightly, median=3_000, confidence=0.5)
    await _seed_observation(db_session, healthy, median=85_000)

    estimate = await SalaryService(db_session).estimate(_slice([fortnightly, healthy]))

    assert estimate is not None
    assert estimate.sample_size == 1
    assert estimate.median == 85_000


async def test_non_positive_salary_is_skipped(db_session: AsyncSession) -> None:
    poisoned = await _seed_job(db_session, "j1")
    healthy = await _seed_job(db_session, "j2")
    await _seed_observation(db_session, poisoned, median=0)
    await _seed_observation(db_session, healthy, median=85_000)

    estimate = await SalaryService(db_session).estimate(_slice([poisoned, healthy]))

    assert estimate is not None
    assert estimate.sample_size == 1
    assert estimate.median == 85_000
