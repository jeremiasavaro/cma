"""Unit tests for app.services.matching: scoring, gaps, matching rules (pure, no DB)."""

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.services.cv.schemas import Skill, UserProfile
from app.services.market.schemas import MarketCriteria, MarketSlice, SkillDemand, SkillFrequency
from app.services.matching import compute_match
from app.services.matching.gaps import importance_for
from app.services.matching.schemas import BREAKDOWN_SKILLS
from app.services.matching.scoring import confidence_for

ROOT = Path(__file__).resolve().parents[2]
SINCE = datetime(2026, 11, 8, tzinfo=UTC)


def _profile(*names: str) -> UserProfile:
    return UserProfile(skills=[Skill(name=n) for n in names], seniority="mid")


def _market(freqs: dict[str, float], sample_size: int = 100) -> MarketSlice:
    skills = [
        SkillFrequency(name=n, job_count=round(f * sample_size), frequency=f)
        for n, f in freqs.items()
    ]
    return MarketSlice(
        criteria=MarketCriteria(role="Backend Engineer"),
        jobs=[],
        total_matched=sample_size,
        sample_size=sample_size,
        recency_days=30,
        since=SINCE,
        demand=SkillDemand(sample_size=sample_size, skills=skills),
    )


def _freqs(n: int, step: float) -> dict[str, float]:
    """n distinct skills S0..S{n-1} with descending frequencies step*n, step*(n-1), ... step*1."""
    return {f"S{i}": round(step * (n - i), 4) for i in range(n)}


WORKED = {"Python": 0.70, "Docker": 0.55, "Kubernetes": 0.30}


def test_worked_example():
    result = compute_match(_profile("Python", "Docker"), _market(WORKED))

    assert result.current == pytest.approx(125 / 155)
    assert result.current == pytest.approx(0.81, abs=0.005)
    assert result.breakdown == {BREAKDOWN_SKILLS: result.current}
    assert [g.skill for g in result.skill_gaps] == ["Kubernetes"]
    assert (result.sample_size, result.recency_days, result.since) == (100, 30, SINCE)


def test_empty_market_is_zero_low_and_has_no_gaps():
    for market in (_market({}, sample_size=0), _market({}, sample_size=50)):
        result = compute_match(_profile("Python"), market)

        assert (result.current, result.potential) == (0.0, 0.0)
        assert result.confidence == "low"
        assert result.skill_gaps == []


def test_sample_size_zero_with_skills_listed_is_still_empty():
    result = compute_match(_profile(), _market(WORKED, sample_size=0))

    assert result.current == 0.0
    assert result.confidence == "low"
    assert result.skill_gaps == []


def test_user_without_skills_gets_all_market_skills_as_gaps():
    result = compute_match(_profile(), _market(WORKED))

    assert result.current == 0.0
    assert [g.skill for g in result.skill_gaps] == ["Python", "Docker", "Kubernetes"]


def test_user_with_every_skill_has_full_score_and_no_gaps():
    result = compute_match(_profile("Python", "Docker", "Kubernetes"), _market(WORKED))

    assert result.current == 1.0
    assert result.potential == 1.0
    assert result.skill_gaps == []


def test_matching_is_case_insensitive():
    result = compute_match(_profile("python", " DOCKER "), _market(WORKED))

    assert [g.skill for g in result.skill_gaps] == ["Kubernetes"]


def test_user_skills_outside_market_are_ignored():
    base = compute_match(_profile("Python"), _market(WORKED))
    extra = compute_match(_profile("Python", "Cobol", "Fortran"), _market(WORKED))

    assert extra.current == base.current
    assert extra.skill_gaps == base.skill_gaps


def test_gaps_are_ordered_by_frequency_then_name():
    market = _market({"Zed": 0.4, "Beta": 0.4, "Alpha": 0.4, "Top": 0.9})

    names = [g.skill for g in compute_match(_profile(), market).skill_gaps]

    assert names == ["Top", "Alpha", "Beta", "Zed"]


@pytest.mark.parametrize(
    ("frequency", "expected"),
    [
        (1.0, "high"),
        (0.5, "high"),
        (0.4999, "medium"),
        (0.25, "medium"),
        (0.2499, "low"),
        (0.0, "low"),
    ],
)
def test_importance_thresholds(frequency, expected):
    assert importance_for(frequency) == expected


def test_gap_priority_equals_frequency_and_weeks_is_none():
    gaps = compute_match(_profile(), _market(WORKED)).skill_gaps

    assert all(g.priority == g.market_frequency for g in gaps)
    assert all(g.estimated_learning_weeks is None for g in gaps)
    assert [g.importance for g in gaps] == ["high", "high", "medium"]


def test_potential_counts_only_top_five_gaps():
    freqs = {f"S{i}": 0.1 * (8 - i) for i in range(7)}  # 0.7, 0.6, ... 0.1
    result = compute_match(_profile(), _market(freqs))

    top5 = sum(list(freqs.values())[:5])
    assert result.potential == pytest.approx(top5 / sum(freqs.values()))
    assert result.potential < 1.0


def test_potential_with_fewer_than_five_gaps_counts_all():
    result = compute_match(_profile("Python"), _market(WORKED))

    assert result.current < 1.0
    assert result.potential == 1.0


@pytest.mark.parametrize(
    ("sample_size", "expected"),
    [(0, "low"), (29, "low"), (30, "medium"), (99, "medium"), (100, "high"), (5000, "high")],
)
def test_confidence_thresholds(sample_size, expected):
    assert confidence_for(sample_size, True) == expected
    assert compute_match(_profile(), _market(WORKED, sample_size)).confidence == (
        "low" if sample_size == 0 else expected
    )


def test_no_data_result_shape_is_uniform():
    result = compute_match(_profile("Python"), _market({}, sample_size=200))

    assert (result.current, result.potential) == (0.0, 0.0)
    assert result.breakdown == {BREAKDOWN_SKILLS: 0.0}
    assert result.confidence == "low"  # large sample but nothing to compare against
    assert result.skill_gaps == []
    assert result.sample_size == 200


def test_confidence_is_low_without_data_whatever_the_sample():
    assert confidence_for(5000, False) == "low"


def test_all_zero_frequency_market_is_no_data():
    result = compute_match(_profile("Python"), _market({"Python": 0.0, "Go": 0.0}, 200))

    assert (result.current, result.potential) == (0.0, 0.0)
    assert result.confidence == "low"
    assert result.skill_gaps == []


def test_zero_frequency_market_skill_is_not_a_gap():
    result = compute_match(_profile(), _market({"Python": 0.6, "Go": 0.0}))

    assert [g.skill for g in result.skill_gaps] == ["Python"]


def test_duplicate_user_skills_equal_a_single_one():
    once = compute_match(_profile("Python"), _market(WORKED))
    twice = compute_match(_profile("Python", "python", " PYTHON "), _market(WORKED))

    assert twice == once


def test_duplicate_market_names_collapse_to_one_gap_counted_once():
    market = _market({"Docker": 0.5, "docker": 0.4, "Python": 0.5})
    result = compute_match(_profile("Python"), market)

    assert [(g.skill, g.market_frequency) for g in result.skill_gaps] == [("Docker", 0.5)]
    assert result.current == pytest.approx(0.5)  # 0.5 / (0.5 + 0.5): duplicate not in denominator
    assert result.potential == 1.0


def test_duplicate_market_names_owned_by_user_are_counted_once():
    result = compute_match(_profile("docker"), _market({"Docker": 0.5, "DOCKER": 0.5, "Go": 0.5}))

    assert result.current == pytest.approx(0.5)
    assert [g.skill for g in result.skill_gaps] == ["Go"]


def test_exactly_five_gaps_all_count_toward_potential():
    result = compute_match(_profile("Owned"), _market({"Owned": 0.5, **_freqs(5, 0.1)}))

    assert len(result.skill_gaps) == 5
    assert result.potential == 1.0


def test_frequency_tie_across_top_five_boundary_picks_by_canonical_name():
    freqs = {"Owned": 0.9, "a": 0.5, "b": 0.4, "c": 0.3, "d": 0.2, "Zeta": 0.1, "Beta": 0.1}
    result = compute_match(_profile("Owned"), _market(freqs))

    total = sum(freqs.values())
    # Beta wins the 5th slot over Zeta, so potential includes Beta (0.1) but not Zeta.
    assert result.potential == pytest.approx((0.9 + 0.5 + 0.4 + 0.3 + 0.2 + 0.1) / total)
    assert [g.skill for g in result.skill_gaps][-2:] == ["Beta", "Zeta"]


@pytest.mark.parametrize(
    ("user", "market"),
    [
        ("STRASSE", "Straße"),
        ("Caf\u00e9", "Cafe\u0301"),  # composed vs decomposed
        ("Cafe\u0301", "Caf\u00e9"),
        ("\uff30ython", "Python"),  # NFKC folds full-width letters
    ],
)
def test_unicode_equivalent_names_match(user, market):
    result = compute_match(_profile(user), _market({market: 0.5, "Go": 0.5}))

    assert result.current == pytest.approx(0.5)
    assert [g.skill for g in result.skill_gaps] == ["Go"]


def test_blank_names_are_ignored_on_both_sides():
    market = _market({"": 0.9, "   ": 0.9, "Python": 0.5, "Go": 0.5})
    result = compute_match(_profile("", "  ", "Python"), market)

    assert result.current == pytest.approx(0.5)  # blank market skills not in the denominator
    assert [g.skill for g in result.skill_gaps] == ["Go"]


def test_market_with_only_blank_names_is_no_data():
    result = compute_match(_profile(""), _market({"": 0.9}, sample_size=200))

    assert (result.current, result.confidence, result.skill_gaps) == (0.0, "low", [])


@pytest.mark.parametrize(
    ("user", "market"),
    [
        ((), WORKED),
        (("Python",), WORKED),
        (("Kubernetes",), WORKED),
        (("Python", "Docker", "Kubernetes"), WORKED),
        (("a",), _freqs(8, 0.1)),
        (("S0", "S3"), {**_freqs(8, 0.1), "Dup": 0.3, "dup": 0.2, "Zero": 0.0}),
    ],
)
def test_potential_is_never_below_current(user, market):
    result = compute_match(_profile(*user), _market(market))

    assert result.potential >= result.current


def test_matching_modules_do_not_import_heavy_dependencies():
    code = (
        "import sys; import app.services.matching, app.services.matching.service, "
        "app.services.matching.schemas, app.services.matching.skill_match, "
        "app.services.matching.scoring, app.services.matching.gaps; "
        "banned = {'sqlalchemy', 'httpx', 'app.api', 'groq', 'openai'}; "
        "sys.exit(1 if banned & set(sys.modules) else 0)"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)

    assert result.returncode == 0, result.stderr
