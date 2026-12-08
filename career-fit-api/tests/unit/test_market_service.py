"""Unit tests for app.services.market: tokenization, demand math, service wiring (no DB)."""

import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.ingestion.snapshots.manager import DEFAULT_RECENCY_DAYS
from app.services.market.demand import compute_skill_demand
from app.services.market.job_search import (
    MAX_ROLE_TOKENS,
    recency_cutoff,
    search_jobs,
    tokenize_role,
)
from app.services.market.schemas import JobSearchResult, MarketCriteria, MatchedJob
from app.services.market.service import MarketService

ROOT = Path(__file__).resolve().parents[2]
SINCE = datetime(2026, 11, 8, tzinfo=UTC)


def _job(job_id: int, *skills: str) -> MatchedJob:
    return MatchedJob(id=job_id, title="Backend Engineer", skills=list(skills))


# ---------------------------------------------------------------------------
# Tokenization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("Backend Engineer", ["backend", "engineer"]),
        ("Senior Backend Engineer", ["backend", "engineer"]),  # level words are dropped
        ("Jr. Python Developer", ["python", "developer"]),
        ("Backend and Data Engineer", ["backend", "data", "engineer"]),
        ("  BACKEND   backend  Engineer ", ["backend", "engineer"]),  # case + duplicates
        ("C++ Developer", ["c++", "developer"]),
        ("Senior", ["senior"]),  # only stopwords -> kept, never an empty requirement
        ("Staff Lead", ["staff", "lead"]),
        ("", []),
        ("!!! ???", []),
    ],
)
def test_tokenize_role(role: str, expected: list[str]) -> None:
    assert tokenize_role(role) == expected


def test_tokenize_role_caps_token_count() -> None:
    role = " ".join(f"word{i}" for i in range(MAX_ROLE_TOKENS + 5))

    tokens = tokenize_role(role)

    assert tokens == [f"word{i}" for i in range(MAX_ROLE_TOKENS)]


def test_recency_cutoff_is_midnight_utc_minus_window() -> None:
    assert DEFAULT_RECENCY_DAYS == 30
    assert recency_cutoff(date(2026, 12, 8)) == datetime(2026, 11, 8, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Demand
# ---------------------------------------------------------------------------


def test_demand_frequency_and_counts() -> None:
    jobs = [_job(1, "Python", "Docker"), _job(2, "Python"), _job(3, "Go"), _job(4)]

    demand = compute_skill_demand(jobs)

    assert demand.sample_size == 4
    by_name = {s.name: s for s in demand.skills}
    assert by_name["Python"].job_count == 2
    assert by_name["Python"].frequency == 0.5
    assert by_name["Go"].frequency == 0.25
    assert all(0 <= s.frequency <= 1 for s in demand.skills)


def test_demand_empty_set_has_zero_sample_and_no_division_error() -> None:
    demand = compute_skill_demand([])
    assert demand.sample_size == 0
    assert demand.skills == []


def test_demand_counts_duplicate_skill_once_per_job() -> None:
    demand = compute_skill_demand([_job(1, "Python", "Python"), _job(2, "Go")])
    assert {s.name: s.job_count for s in demand.skills}["Python"] == 1


def test_demand_ordering_is_frequency_desc_then_name() -> None:
    jobs = [_job(1, "Zig", "Go", "Python"), _job(2, "Python"), _job(3, "Python", "Go")]

    names = [s.name for s in compute_skill_demand(jobs).skills]

    assert names == ["Python", "Go", "Zig"]  # 3, 2, 1; ties would break by name


def test_demand_tie_breaks_by_name_regardless_of_input_order() -> None:
    forward = compute_skill_demand([_job(1, "b", "a", "C")])
    backward = compute_skill_demand([_job(1, "C", "a", "b")])
    assert [s.name for s in forward.skills] == ["a", "b", "C"]
    assert forward == backward


# ---------------------------------------------------------------------------
# search_jobs query building (compiled SQL, mocked session)
# ---------------------------------------------------------------------------


def _sql(stmt: object) -> str:
    """Compiled SQL followed by its bound parameter values, so tests can assert on both."""
    compiled = stmt.compile(dialect=postgresql.dialect())  # type: ignore[attr-defined]
    return f"{compiled} {compiled.params}"


def _search_session() -> tuple[AsyncMock, list[str]]:
    """A mocked session that records every compiled statement it receives."""
    captured: list[str] = []
    session = AsyncMock()

    async def scalar(stmt: object) -> int:
        captured.append(_sql(stmt))
        return 0

    async def execute(stmt: object) -> MagicMock:
        captured.append(_sql(stmt))
        result = MagicMock()
        result.all.return_value = []
        return result

    session.scalar.side_effect = scalar
    session.execute.side_effect = execute
    return session, captured


async def test_search_applies_window_keywords_and_all_filters() -> None:
    session, captured = _search_session()
    criteria = MarketCriteria(
        role="Senior Backend Engineer",
        location="Argentina",
        work_mode="Remote",
        skills=["Python", " go "],
    )

    result = await search_jobs(session, criteria, as_of=date(2026, 12, 8))

    count_sql = captured[0]
    assert "jobs.last_seen_at >=" in count_sql
    assert count_sql.count("jobs.title ILIKE") == 2  # backend + engineer
    assert "'backend'" in count_sql
    assert "'engineer'" in count_sql
    assert "senior" not in count_sql  # level words are not required in the title
    assert "jobs.location ILIKE" in count_sql
    assert "lower(jobs.work_mode) =" in count_sql
    assert "job_skills" in count_sql
    assert result.total_count == 0
    assert result.jobs == []
    assert result.since == datetime(2026, 11, 8, tzinfo=UTC)


async def test_search_without_optional_filters_only_uses_window_and_title() -> None:
    session, captured = _search_session()

    await search_jobs(session, MarketCriteria(role="Backend Engineer"))

    count_sql = captured[0]
    assert "jobs.location" not in count_sql
    assert "work_mode" not in count_sql
    assert "job_skills" not in count_sql


async def test_search_with_no_keywords_returns_empty_without_querying() -> None:
    session, captured = _search_session()

    result = await search_jobs(session, MarketCriteria(role="???"))

    assert result.total_count == 0
    assert result.jobs == []
    assert captured == []


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


async def test_service_composes_search_and_demand_and_never_commits() -> None:
    since = SINCE
    jobs = [_job(1, "Python", "Docker"), _job(2, "Python")]
    search = AsyncMock(
        return_value=JobSearchResult(jobs=jobs, total_count=5, since=since, recency_days=30)
    )
    session = AsyncMock()
    service = MarketService(session, search=search)

    result = await service.get_market_slice(
        "Backend Engineer", location="Argentina", work_mode="remote", skills=["Python"]
    )

    criteria = search.await_args.args[1]
    assert criteria == MarketCriteria(
        role="Backend Engineer", location="Argentina", work_mode="remote", skills=["Python"]
    )
    assert result.total_matched == 5  # all matches in the window
    assert result.sample_size == 2  # jobs the statistics were computed on
    assert result.demand.sample_size == 2
    assert result.demand.skills[0].name == "Python"
    assert result.demand.skills[0].frequency == 1.0
    assert result.recency_days == 30
    assert result.since == since
    session.commit.assert_not_called()


async def test_service_empty_result_has_zero_sample_size() -> None:
    search = AsyncMock(
        return_value=JobSearchResult(jobs=[], total_count=0, since=SINCE, recency_days=30)
    )

    result = await MarketService(AsyncMock(), search=search).get_market_slice("Backend Engineer")

    assert result.sample_size == 0
    assert result.demand.skills == []
    assert result.criteria.skills == []


async def test_service_reports_recency_days_from_the_search_result() -> None:
    """An injected search decides the window; the slice must not stamp its own value."""
    search = AsyncMock(
        return_value=JobSearchResult(jobs=[], total_count=0, since=SINCE, recency_days=7)
    )

    result = await MarketService(AsyncMock(), search=search).get_market_slice("Backend Engineer")

    assert result.recency_days == 7


async def test_search_result_carries_default_recency_days() -> None:
    session, _ = _search_session()

    found = await search_jobs(session, MarketCriteria(role="Backend Engineer"))
    empty = await search_jobs(session, MarketCriteria(role="???"))

    assert found.recency_days == empty.recency_days == DEFAULT_RECENCY_DAYS


async def test_search_uses_at_most_max_role_tokens() -> None:
    session, captured = _search_session()
    role = " ".join(f"word{i}" for i in range(MAX_ROLE_TOKENS + 5))

    await search_jobs(session, MarketCriteria(role=role))

    assert captured[0].count("jobs.title ILIKE") == MAX_ROLE_TOKENS


# ---------------------------------------------------------------------------
# Criteria validation (caps and whitespace normalization)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"role": "x" * 201},
        {"role": "Backend", "location": "x" * 201},
        {"role": "Backend", "work_mode": "x" * 201},
        {"role": "Backend", "skills": ["x"] * 51},
        {"role": "Backend", "skills": ["x" * 101]},
        {"role": "   "},
        {"role": ""},
    ],
)
def test_criteria_rejects_oversized_or_blank_role(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        MarketCriteria(**kwargs)


def test_criteria_accepts_values_at_the_limits() -> None:
    criteria = MarketCriteria(role="r" * 200, location="l" * 200, skills=["s" * 100] * 50)
    assert len(criteria.skills) == 50


def test_criteria_validation_error_does_not_echo_input() -> None:
    secret = "jane.doe@example.com " + "x" * 200

    with pytest.raises(ValidationError) as exc:
        MarketCriteria(role=secret)

    assert "jane.doe" not in str(exc.value)


def test_criteria_strips_and_blank_filters_become_none() -> None:
    criteria = MarketCriteria(
        role="  Backend Engineer ",
        location="   ",
        work_mode="  Remote ",
        skills=["  Python ", "", "   ", "Go"],
    )

    assert criteria.role == "Backend Engineer"
    assert criteria.location is None
    assert criteria.work_mode == "Remote"
    assert criteria.skills == ["Python", "Go"]


async def test_blank_filters_add_no_query_conditions() -> None:
    session, captured = _search_session()
    criteria = MarketCriteria(role="Backend", location=" ", work_mode="\t", skills=[" "])

    await search_jobs(session, criteria)

    assert "jobs.location" not in captured[0]
    assert "work_mode" not in captured[0]
    assert "job_skills" not in captured[0]


# ---------------------------------------------------------------------------
# Lazy imports
# ---------------------------------------------------------------------------


def test_light_modules_import_without_loading_sqlalchemy() -> None:
    code = (
        "import sys; import app.services.market.demand, app.services.market.schemas; "
        "sys.exit(1 if 'sqlalchemy' in sys.modules else 0)"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)

    assert result.returncode == 0, result.stderr
