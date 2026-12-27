"""Unit tests for the salary service's pure parts (stats, schemas, observation reduction)."""

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.services.salary.observations import observation_value
from app.services.salary.schemas import SalaryEstimate
from app.services.salary.stats import (
    HIGH_CONFIDENCE_MIN_SAMPLE,
    MEDIUM_CONFIDENCE_MIN_SAMPLE,
    compute_estimate,
    confidence_for,
    percentiles,
)

ROOT = Path(__file__).resolve().parents[2]


# --- percentiles ---------------------------------------------------------------


def test_percentiles_worked_example():
    assert percentiles([60_000, 70_000, 80_000, 95_000, 120_000]) == (70_000, 80_000, 95_000)


def test_percentiles_input_order_is_irrelevant():
    assert percentiles([120_000, 60_000, 95_000, 70_000, 80_000]) == (70_000, 80_000, 95_000)


def test_percentiles_single_value_repeats_it():
    assert percentiles([85_000]) == (85_000, 85_000, 85_000)


def test_percentiles_two_values_interpolate():
    assert percentiles([50_000, 100_000]) == (62_500, 75_000, 87_500)


def test_percentiles_empty_raises():
    with pytest.raises(ValueError):
        percentiles([])


@pytest.mark.parametrize(
    "values",
    [
        [1.0],
        [5.0, 5.0, 5.0],
        [1.0, 2.0],
        [10.0, 20.0, 30.0, 40.0],
        [100.0, 1.0, 50.0, 2.0, 99.0, 3.0],
    ],
)
def test_percentiles_never_cross(values):
    p25, median, p75 = percentiles(values)

    assert p25 <= median <= p75
    assert min(values) <= p25 and p75 <= max(values)


def test_percentiles_identical_values_collapse():
    assert percentiles([90_000, 90_000, 90_000, 90_000]) == (90_000, 90_000, 90_000)


# --- confidence ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("sample_size", "expected"),
    [
        (HIGH_CONFIDENCE_MIN_SAMPLE, "high"),
        (HIGH_CONFIDENCE_MIN_SAMPLE + 100, "high"),
        (HIGH_CONFIDENCE_MIN_SAMPLE - 1, "medium"),
        (MEDIUM_CONFIDENCE_MIN_SAMPLE, "medium"),
        (MEDIUM_CONFIDENCE_MIN_SAMPLE - 1, "low"),
        (1, "low"),
        (0, "low"),
    ],
)
def test_confidence_thresholds(sample_size, expected):
    assert confidence_for(sample_size) == expected


# --- compute_estimate ----------------------------------------------------------


def test_compute_estimate_no_values_is_none():
    assert compute_estimate([]) is None


def test_compute_estimate_only_non_positive_values_is_none():
    assert compute_estimate([0.0, -50_000.0]) is None


def test_compute_estimate_drops_non_positive_values():
    estimate = compute_estimate([0.0, 80_000.0])

    assert estimate is not None
    assert estimate.sample_size == 1
    assert (estimate.p25, estimate.median, estimate.p75) == (80_000, 80_000, 80_000)
    assert estimate.confidence == "low"


def test_compute_estimate_worked_example():
    estimate = compute_estimate([60_000.0, 70_000.0, 80_000.0, 95_000.0, 120_000.0])

    assert estimate is not None
    assert (estimate.p25, estimate.median, estimate.p75) == (70_000, 80_000, 95_000)
    assert estimate.sample_size == 5
    assert estimate.confidence == "low"
    assert estimate.currency == "USD"


def test_compute_estimate_confidence_tracks_usable_sample():
    values = [50_000.0 + i * 1_000 for i in range(MEDIUM_CONFIDENCE_MIN_SAMPLE)]

    estimate = compute_estimate(values)

    assert estimate is not None
    assert estimate.sample_size == MEDIUM_CONFIDENCE_MIN_SAMPLE
    assert estimate.confidence == "medium"


def test_compute_estimate_high_confidence():
    values = [50_000.0 + i * 1_000 for i in range(HIGH_CONFIDENCE_MIN_SAMPLE)]

    estimate = compute_estimate(values)

    assert estimate is not None
    assert estimate.confidence == "high"


# --- SalaryEstimate schema -----------------------------------------------------


def test_estimate_rejects_crossed_percentiles():
    with pytest.raises(ValidationError):
        SalaryEstimate(p25=90_000, median=80_000, p75=95_000, confidence="low", sample_size=3)


def test_estimate_rejects_zero_salary():
    with pytest.raises(ValidationError):
        SalaryEstimate(p25=0, median=0, p75=0, confidence="low", sample_size=1)


def test_estimate_rejects_zero_sample():
    with pytest.raises(ValidationError):
        SalaryEstimate(p25=1, median=1, p75=1, confidence="low", sample_size=0)


# --- observation_value ---------------------------------------------------------


def test_observation_value_prefers_median():
    assert observation_value(Decimal(80_000), Decimal(100_000), Decimal(95_000)) == 95_000


def test_observation_value_falls_back_to_midpoint():
    assert observation_value(Decimal(80_000), Decimal(100_000), None) == 90_000


def test_observation_value_median_alone_is_usable():
    assert observation_value(None, None, Decimal(95_000)) == 95_000


@pytest.mark.parametrize(
    ("min_s", "max_s", "median_s"),
    [
        (Decimal(80_000), None, None),
        (None, Decimal(100_000), None),
        (None, None, None),
        # Ingestion copies a single bound into the median; still not an estimate.
        (Decimal(80_000), None, Decimal(80_000)),
        (None, Decimal(100_000), Decimal(100_000)),
    ],
)
def test_observation_value_single_bound_or_nothing_is_unusable(min_s, max_s, median_s):
    assert observation_value(min_s, max_s, median_s) is None


# --- import isolation ----------------------------------------------------------


def test_salary_light_modules_do_not_import_heavy_dependencies():
    code = (
        "import sys; import app.services.salary, app.services.salary.schemas, "
        "app.services.salary.stats; "
        "banned = {'sqlalchemy', 'httpx', 'app.api', 'groq', 'openai'}; "
        "sys.exit(1 if banned & set(sys.modules) else 0)"
    )

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)

    assert result.returncode == 0, result.stderr
