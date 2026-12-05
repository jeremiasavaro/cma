"""Unit tests for the pure skill-matching logic in app.services.cv.normalizer (no DB)."""

import pytest

from app.services.cv.normalizer import SkillNormalizer, clean_skill_name

CANONICAL = ["Python", "JavaScript", "React", "PostgreSQL", "Node.js", "Docker"]


@pytest.fixture
def normalizer() -> SkillNormalizer:
    return SkillNormalizer(CANONICAL)


@pytest.mark.parametrize("raw", ["Python", "python", "PYTHON", "  pYtHoN  "])
def test_exact_match_is_case_insensitive_and_trimmed(normalizer: SkillNormalizer, raw: str) -> None:
    assert normalizer.match(raw) == "Python"


def test_fuzzy_hit_above_cutoff(normalizer: SkillNormalizer) -> None:
    assert normalizer.match("Postgresql ") == "PostgreSQL"  # exact after lowercasing
    assert normalizer.match("Javascrpt") == "JavaScript"  # typo, ratio ~0.95
    assert normalizer.match("Postgres SQL") == "PostgreSQL"  # extra space, still within bounds
    assert normalizer.match("Postgresq") == "PostgreSQL"  # truncated typo
    assert normalizer.match("Javascipt") == "JavaScript"  # dropped letter


def test_fuzzy_miss_below_cutoff(normalizer: SkillNormalizer) -> None:
    assert normalizer.match("Java") is None  # vs JavaScript ~0.57
    assert normalizer.match("Kubernetes") is None


def test_first_letter_guard_blocks_lookalike_technologies(normalizer: SkillNormalizer) -> None:
    # "Preact" is ~0.91 similar to "React" but is a different technology.
    assert normalizer.match("Preact") is None


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("nuxt.js", ["Next.js"]),  # '.' -> exact only (ratio 0.86 would merge them)
        ("Scalaz", ["Scala"]),  # short name -> exact only (ratio 0.91 would merge them)
        ("Python 3", ["Python"]),  # digits -> exact only
        ("Angular 2", ["Angular"]),
        ("Reactive Programming", ["React"]),  # length ratio far outside +-25%
    ],
)
def test_fuzzy_never_merges_lookalike_names(raw: str, canonical: list[str]) -> None:
    normalizer = SkillNormalizer(canonical)
    assert normalizer.match(raw) is None
    assert normalizer.normalize(raw) == raw  # kept as the user wrote it


def test_exact_match_still_works_for_short_and_dotted_names() -> None:
    normalizer = SkillNormalizer(["Next.js", "Scala", "Go"])
    assert normalizer.match("next.js") == "Next.js"
    assert normalizer.match("SCALA") == "Scala"


def test_length_ratio_bound_filters_candidates() -> None:
    # "typescripts" (11) vs "typescript" (10) is fine; a 2x longer name is not a typo.
    normalizer = SkillNormalizer(["TypeScript"])
    assert normalizer.match("typescripts") == "TypeScript"
    assert normalizer.match("typescriptfullstackdeveloper") is None


def test_normalize_is_memoized_per_lowercase_name_without_losing_casing() -> None:
    normalizer = SkillNormalizer(["Python", "PostgreSQL"])
    assert normalizer.normalize("Postgres SQL") == "PostgreSQL"
    assert normalizer.normalize("postgres  sql") == "PostgreSQL"
    assert "postgres sql" in normalizer._match_cache
    # An unmatched name is cached as a miss but each spelling keeps its own casing.
    assert normalizer.normalize("Rustacean") == "Rustacean"
    assert normalizer.normalize("rustacean") == "rustacean"
    assert normalizer._match_cache["rustacean"] is None


def test_cutoff_is_configurable() -> None:
    strict = SkillNormalizer(CANONICAL, cutoff=0.99)
    assert strict.match("Javascrpt") is None


def test_unmatched_passes_through_cleaned(normalizer: SkillNormalizer) -> None:
    assert normalizer.normalize("  Rust\x00   lang ") == "Rust lang"


def test_normalize_all_keeps_order_and_length(normalizer: SkillNormalizer) -> None:
    result = normalizer.normalize_all(["python", "Rust", "", "docker"])
    assert result == ["Python", "Rust", "", "Docker"]


def test_empty_taxonomy_still_cleans() -> None:
    assert SkillNormalizer([]).normalize_all([" Go ", "SQL"]) == ["Go", "SQL"]


def test_case_colliding_canonical_names_resolve_deterministically() -> None:
    first = SkillNormalizer(["sql", "SQL"]).match("Sql")
    second = SkillNormalizer(["SQL", "sql"]).match("Sql")
    assert first == second


def test_clean_skill_name_caps_length_and_strips_control_chars() -> None:
    assert clean_skill_name("a\x00b\tc\n d") == "ab c d"
    assert len(clean_skill_name("x" * 1000)) == 200
