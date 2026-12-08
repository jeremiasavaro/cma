"""Job search: given target criteria, return matching recent jobs (MVP: title keywords)."""

import re
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.snapshots.manager import DEFAULT_RECENCY_DAYS
from app.models.job import Job
from app.models.job_skill import JobSkill
from app.models.skill import Skill
from app.services.market.schemas import JobSearchResult, MarketCriteria, MatchedJob

# Cap on jobs returned; total_count still reports every match.
MAX_JOBS = 1000

# Max role keywords used in the query: each one adds a bind parameter (avoids parameter blowup).
MAX_ROLE_TOKENS = 10

# Words that describe level or are filler: they must not be required in the job title.
STOPWORDS = frozenset(
    {"senior", "sr", "junior", "jr", "mid", "lead", "staff", "principal", "and", "of", "the", "a"}
)

_TOKEN_RE = re.compile(r"[\w+#.]+")


def tokenize_role(role: str) -> list[str]:
    """Split a role into lowercase keywords without stopwords unless nothing else remains."""
    tokens = [t for t in (t.strip(".") for t in _TOKEN_RE.findall(role.lower())) if t]
    meaningful = [t for t in tokens if t not in STOPWORDS]
    return list(dict.fromkeys(meaningful or tokens))[:MAX_ROLE_TOKENS]


def recency_cutoff(as_of: date | None = None) -> datetime:
    """Start of the recency window: midnight UTC of `as_of` minus 30 days (as in snapshots)."""
    as_of = as_of or datetime.now(UTC).date()
    return datetime.combine(as_of, time.min, tzinfo=UTC) - timedelta(days=DEFAULT_RECENCY_DAYS)


def _build_conditions(
    criteria: MarketCriteria, tokens: list[str], cutoff: datetime
) -> list[ColumnElement[bool]]:
    """WHERE conditions: recency window, every keyword in the title, then optional filters."""
    conditions = [Job.last_seen_at >= cutoff]
    conditions += [Job.title.icontains(token, autoescape=True) for token in tokens]
    if criteria.location:
        conditions.append(Job.location.icontains(criteria.location, autoescape=True))
    if criteria.work_mode:
        conditions.append(func.lower(Job.work_mode) == criteria.work_mode.lower())
    skill_names = [s.lower() for s in criteria.skills]
    if skill_names:
        any_skill = (
            select(JobSkill.job_id)
            .join(Skill, Skill.id == JobSkill.skill_id)
            .where(func.lower(Skill.name).in_(skill_names))
        )
        conditions.append(Job.id.in_(any_skill))
    return conditions


async def _skills_by_job(session: AsyncSession, job_ids: list[int]) -> dict[int, list[str]]:
    """Skill names per job id, in one query."""
    if not job_ids:
        return {}
    result = await session.execute(
        select(JobSkill.job_id, Skill.name)
        .join(Skill, Skill.id == JobSkill.skill_id)
        .where(JobSkill.job_id.in_(job_ids))
        .order_by(JobSkill.job_id, Skill.name)
    )
    by_job: dict[int, list[str]] = {}
    for job_id, name in result.all():
        by_job.setdefault(job_id, []).append(name)
    return by_job


async def search_jobs(
    session: AsyncSession, criteria: MarketCriteria, as_of: date | None = None
) -> JobSearchResult:
    """Return recent jobs matching the criteria (newest first) and the total match count."""
    cutoff = recency_cutoff(as_of)
    tokens = tokenize_role(criteria.role)
    if not tokens:
        return JobSearchResult(
            jobs=[], total_count=0, since=cutoff, recency_days=DEFAULT_RECENCY_DAYS
        )

    where = and_(*_build_conditions(criteria, tokens, cutoff))
    total = await session.scalar(select(func.count(Job.id)).where(where)) or 0
    # Column-only select: avoids the eager relationship loading configured on Job.
    rows = (
        await session.execute(
            select(Job.id, Job.title, Job.location, Job.work_mode, Job.posted_at)
            .where(where)
            .order_by(Job.posted_at.desc().nulls_last(), Job.id)
            .limit(MAX_JOBS)
        )
    ).all()
    skills = await _skills_by_job(session, [row.id for row in rows])
    jobs = [
        MatchedJob(
            id=row.id,
            title=row.title,
            location=row.location,
            work_mode=row.work_mode,
            posted_at=row.posted_at,
            skills=skills.get(row.id, []),
        )
        for row in rows
    ]
    return JobSearchResult(
        jobs=jobs, total_count=total, since=cutoff, recency_days=DEFAULT_RECENCY_DAYS
    )
