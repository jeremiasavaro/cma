"""Integration tests for the market service against a real PostgreSQL (throwaway database).

Never touches the app's own database: `career_fit_market_test` is created on the same
server the app config points to (host, port and credentials come from DATABASE_URL via
app.config; nothing is hardcoded), dropped at the end, and tables are truncated per test.
The module skips cleanly when that server is unreachable.
"""

import asyncio
import socket
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.database import Base
from app.ingestion.snapshots.manager import SnapshotManager
from app.models.job import Job
from app.models.job_skill import JobSkill
from app.models.skill import Skill
from app.services.market import job_search
from app.services.market.job_search import recency_cutoff
from app.services.market.service import MarketService

_BASE_URL: URL = make_url(get_settings().DATABASE_URL)
_TEST_DB_NAME = "career_fit_market_test"
_ADMIN_URL = _BASE_URL.set(database="postgres")
_TEST_DB_URL = _BASE_URL.set(database=_TEST_DB_NAME)
_TABLES = "job_skills, jobs, skills, market_snapshots"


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
def market_test_db() -> Any:
    """Session-scoped, sync fixture: own event loops via asyncio.run (avoids cross-loop issues)."""
    asyncio.run(_recreate_database())
    yield _TEST_DB_URL
    asyncio.run(_drop_database())


@pytest_asyncio.fixture
async def db_session(market_test_db: URL) -> Any:
    """A per-test AsyncSession on truncated tables."""
    engine = create_async_engine(market_test_db, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {_TABLES} RESTART IDENTITY CASCADE"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


NOW = datetime.now(UTC)
_UNSET: Any = object()


async def _seed(
    session: AsyncSession,
    external_id: str,
    title: str,
    skills: list[str],
    *,
    days_ago: int = 1,
    location: str | None = "Remote - Americas",
    work_mode: str | None = "remote",
    posted_at: datetime | None = _UNSET,
    last_seen_at: datetime | None = None,
) -> None:
    """Insert one job seen `days_ago` days ago, linked to the named skills (created on demand).

    `posted_at` defaults to the seen time (pass None for a NULL); `last_seen_at` overrides it.
    """
    seen = last_seen_at or NOW - timedelta(days=days_ago)
    job = Job(
        external_id=external_id,
        title=title,
        location=location,
        work_mode=work_mode,
        posted_at=seen if posted_at is _UNSET else posted_at,
        last_seen_at=seen,
    )
    session.add(job)
    await session.flush()
    for name in skills:
        skill = await session.scalar(select(Skill).where(Skill.name == name))
        if skill is None:
            skill = Skill(name=name)
            session.add(skill)
            await session.flush()
        session.add(JobSkill(job_id=job.id, skill_id=skill.id))
    await session.commit()


@pytest_asyncio.fixture
async def seeded(db_session: AsyncSession) -> AsyncSession:
    """Five jobs: three match 'Backend Engineer' in the window, one is stale, one is unrelated."""
    await _seed(db_session, "j1", "Senior Backend Engineer", ["Python", "Docker"], days_ago=1)
    await _seed(
        db_session,
        "j2",
        "Backend Engineer (Python)",
        ["Python"],
        days_ago=2,
        location="Buenos Aires, Argentina",
        work_mode="hybrid",
    )
    await _seed(db_session, "j3", "backend engineering lead", ["Go"], days_ago=3)
    await _seed(db_session, "j4", "Backend Engineer", ["Python", "Kafka"], days_ago=40)  # stale
    await _seed(db_session, "j5", "Product Designer", ["Figma"], days_ago=1)
    return db_session


async def test_slice_matches_title_keywords_and_computes_demand(seeded: AsyncSession) -> None:
    """Title keywords are case-insensitive, level words are ignored, demand is per matched job."""
    result = await MarketService(seeded).get_market_slice("Senior Backend Engineer")

    assert {j.title for j in result.jobs} == {
        "Senior Backend Engineer",
        "Backend Engineer (Python)",
        "backend engineering lead",
    }
    assert result.total_matched == 3
    assert result.sample_size == 3
    assert result.demand.sample_size == 3
    freq = {s.name: (s.job_count, s.frequency) for s in result.demand.skills}
    assert freq["Python"] == (2, pytest.approx(2 / 3))
    assert freq["Go"] == (1, pytest.approx(1 / 3))
    assert [s.name for s in result.demand.skills][0] == "Python"
    assert sorted(result.jobs[0].skills) == result.jobs[0].skills


async def test_jobs_older_than_30_days_are_excluded(seeded: AsyncSession) -> None:
    """j4 matches the title but was last seen 40 days ago: it (and its Kafka skill) is excluded."""
    result = await MarketService(seeded).get_market_slice("Backend Engineer")

    assert result.total_matched == 3
    assert "Kafka" not in {s.name for s in result.demand.skills}
    assert result.recency_days == 30
    assert result.since < NOW - timedelta(days=29)
    assert result.since > NOW - timedelta(days=32)


async def test_filters_combine_with_and_semantics(seeded: AsyncSession) -> None:
    service = MarketService(seeded)

    by_mode = await service.get_market_slice("Backend Engineer", work_mode="hybrid")
    by_location = await service.get_market_slice("Backend Engineer", location="argentina")
    by_skill = await service.get_market_slice("Backend Engineer", skills=["go", "Kafka"])
    combined = await service.get_market_slice(
        "Backend Engineer", work_mode="remote", skills=["Python"]
    )

    assert [j.title for j in by_mode.jobs] == ["Backend Engineer (Python)"]
    assert [j.title for j in by_location.jobs] == ["Backend Engineer (Python)"]
    # 'Kafka' only exists on the stale job, so only the Go job remains.
    assert [j.title for j in by_skill.jobs] == ["backend engineering lead"]
    assert [j.title for j in combined.jobs] == ["Senior Backend Engineer"]


async def test_no_match_returns_empty_slice(seeded: AsyncSession) -> None:
    result = await MarketService(seeded).get_market_slice("Quantum Chef")

    assert result.jobs == []
    assert result.total_matched == 0
    assert result.sample_size == 0
    assert result.demand.skills == []


async def test_like_wildcards_in_filters_are_not_interpreted(seeded: AsyncSession) -> None:
    """A '%' in location must be matched literally, not as 'match anything'."""
    result = await MarketService(seeded).get_market_slice("Backend Engineer", location="%")

    assert result.total_matched == 0


async def test_service_is_read_only(seeded: AsyncSession) -> None:
    """The slice must not create, change or delete rows."""
    before = await seeded.scalar(select(func.count(Job.id)))

    await MarketService(seeded).get_market_slice("Backend Engineer")

    assert await seeded.scalar(select(func.count(Job.id))) == before
    assert not seeded.new and not seeded.dirty and not seeded.deleted


async def test_cap_keeps_newest_by_posted_at_with_id_tiebreak_and_nulls_last(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With MAX_JOBS=3: total counts all matches, kept = newest first, ties by id, NULL last."""
    monkeypatch.setattr(job_search, "MAX_JOBS", 3)
    newest = NOW - timedelta(days=1)
    await _seed(db_session, "x", "Backend Engineer X", [], posted_at=None)  # id 1, NULL
    await _seed(db_session, "y", "Backend Engineer Y", [], posted_at=NOW - timedelta(days=5))
    await _seed(db_session, "z", "Backend Engineer Z", [], posted_at=newest)  # id 3
    await _seed(db_session, "w", "Backend Engineer W", [], posted_at=newest)  # id 4

    result = await MarketService(db_session).get_market_slice("Backend Engineer")

    assert result.total_matched == 4
    assert result.sample_size == 3
    assert [j.title[-1] for j in result.jobs] == ["Z", "W", "Y"]  # NULL job dropped


async def test_cap_keeps_null_posted_at_when_there_is_room(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_search, "MAX_JOBS", 2)
    await _seed(db_session, "a", "Backend Engineer A", [], posted_at=None)
    await _seed(db_session, "b", "Backend Engineer B", [])

    result = await MarketService(db_session).get_market_slice("Backend Engineer")

    assert [j.title[-1] for j in result.jobs] == ["B", "A"]  # NULL sorts last


async def test_job_with_two_matching_skills_appears_once(db_session: AsyncSession) -> None:
    """Filtering by two skills a job has must not duplicate the job or inflate counts."""
    await _seed(db_session, "j1", "Backend Engineer", ["Python", "Docker"])
    await _seed(db_session, "j2", "Backend Engineer", ["Docker"])

    result = await MarketService(db_session).get_market_slice(
        "Backend Engineer", skills=["Python", "Docker"]
    )

    assert result.total_matched == 2
    assert [j.id for j in result.jobs] == sorted({j.id for j in result.jobs})
    assert len(result.jobs) == 2
    counts = {s.name: s.job_count for s in result.demand.skills}
    assert counts == {"Docker": 2, "Python": 1}


async def test_window_boundary_is_inclusive_at_the_cutoff(db_session: AsyncSession) -> None:
    """last_seen_at == cutoff counts (>=); one second earlier does not."""
    as_of = date(2026, 12, 8)
    cutoff = recency_cutoff(as_of)
    await _seed(db_session, "at", "Backend Engineer At", [], last_seen_at=cutoff)
    await _seed(
        db_session,
        "before",
        "Backend Engineer Before",
        [],
        last_seen_at=cutoff - timedelta(seconds=1),
    )

    result = await MarketService(db_session).get_market_slice("Backend Engineer", as_of=as_of)

    assert result.since == cutoff
    assert [j.title for j in result.jobs] == ["Backend Engineer At"]
    assert result.total_matched == 1


async def test_market_window_matches_snapshot_window(db_session: AsyncSession) -> None:
    """Market and SnapshotManager must count the same jobs for the same date."""
    as_of = date(2026, 12, 8)
    midnight = datetime.combine(as_of, time.min, tzinfo=UTC)
    cutoff = midnight - timedelta(days=30)
    for ext_id, seen in {
        "old": cutoff - timedelta(seconds=1),
        "edge": cutoff,
        "mid": cutoff + timedelta(days=10),
        "future": midnight + timedelta(days=2),
    }.items():
        await _seed(db_session, ext_id, f"Backend Engineer {ext_id}", [], last_seen_at=seen)

    snapshot = await SnapshotManager(db_session).create_snapshot(as_of)
    result = await MarketService(db_session).get_market_slice("Backend Engineer", as_of=as_of)

    assert result.since == cutoff
    assert result.total_matched == snapshot.total_jobs == 3


async def test_underscore_and_slash_are_matched_literally(db_session: AsyncSession) -> None:
    """'_' in a role token and '/' in a filter are plain characters, not LIKE/escape syntax."""
    await _seed(db_session, "u1", "Data_Eng Developer", ["CI/CD", "C_"], location="EU/Remote")
    await _seed(db_session, "u2", "DataXEng Developer", ["CIXCD", "CX"], location="EU - Remote")

    service = MarketService(db_session)
    by_role = await service.get_market_slice("data_eng")
    by_location = await service.get_market_slice("Developer", location="EU/Remote")
    by_slash_only = await service.get_market_slice("Developer", location="/")
    by_skill = await service.get_market_slice("Developer", skills=["ci/cd"])
    by_skill_underscore = await service.get_market_slice("Developer", skills=["c_"])

    assert [j.title for j in by_role.jobs] == ["Data_Eng Developer"]
    assert [j.title for j in by_location.jobs] == ["Data_Eng Developer"]
    assert [j.title for j in by_slash_only.jobs] == ["Data_Eng Developer"]
    assert [j.title for j in by_skill.jobs] == ["Data_Eng Developer"]
    assert [j.title for j in by_skill_underscore.jobs] == ["Data_Eng Developer"]


async def test_whitespace_only_filters_behave_as_no_filter(seeded: AsyncSession) -> None:
    service = MarketService(seeded)

    plain = await service.get_market_slice("Backend Engineer")
    blank = await service.get_market_slice(
        "  Backend Engineer ", location="  ", work_mode=" ", skills=["", "  "]
    )

    assert blank.total_matched == plain.total_matched == 3
    assert blank.criteria.location is None
    assert blank.criteria.skills == []
