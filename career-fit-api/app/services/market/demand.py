"""Skill demand: how often each skill appears across a set of matched jobs."""

from collections import Counter
from collections.abc import Sequence

from app.services.market.schemas import MatchedJob, SkillDemand, SkillFrequency


def compute_skill_demand(jobs: Sequence[MatchedJob]) -> SkillDemand:
    """Per-skill job count and fraction of jobs (0..1), ordered by frequency then name."""
    sample_size = len(jobs)
    # set() so a skill listed twice on one job counts once.
    # Counter counts the number of jobs each skill appears in.
    counts = Counter(name for job in jobs for name in set(job.skills))
    skills = [
        SkillFrequency(name=name, job_count=count, frequency=count / sample_size)
        for name, count in counts.items()
    ]
    skills.sort(key=lambda s: (-s.frequency, s.name.lower(), s.name))
    return SkillDemand(sample_size=sample_size, skills=skills)
