"""
Skill Normalizer - Maps raw/free-text skill names to the canonical skills taxonomy.

Used by CVExtractor.normalize_skills() to turn whatever text the LLM extracted
from a CV into the canonical skill names stored in the `skills` DB table.

The matching logic is pure (no I/O): SkillNormalizer receives the list of
canonical names. Fetching them from the database is a separate step
(`SkillNormalizer.from_repository`), so the matching can be tested without a DB.
"""

import re
from collections.abc import Iterable, Sequence
from difflib import get_close_matches
from typing import Protocol

# Minimum difflib similarity (0-1) for a fuzzy match. Conservative on purpose:
# a wrong match silently changes the user's skill, a miss only keeps their raw name.
FUZZY_CUTOFF = 0.85
# Fuzzy matching is only safe on longer, "word-like" names. On short names a single
# character is a big similarity swing ("Scalaz" vs "Scala" scores 0.91), so they must match
# exactly. Names with digits or dots (versions, ".js" suffixes) are also exact-only:
# "nuxt.js" scores 0.86 against "Next.js" yet is a different framework.
MIN_FUZZY_CHARS = 7
# A candidate must be within +-25% of the raw name's length to be considered.
FUZZY_LENGTH_TOLERANCE = 0.25
MAX_SKILL_NAME_CHARS = 200  # same cap as the skills.name column

# Control characters (includes NUL, which Postgres rejects) and runs of whitespace.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")


class SkillNameSource(Protocol):
    """Anything that can list canonical skill names (e.g. SkillRepository)."""

    async def list_active_names(self) -> list[str]: ...


def strip_control_chars(text: str) -> str:
    """Remove control characters (NUL included) but keep tabs and newlines.

    Postgres rejects NUL inside text columns, so every string that came from an
    untrusted source (CV text, LLM output) goes through this before being stored.
    """
    return _CONTROL_CHARS.sub("", text)


def clean_skill_name(raw: str) -> str:
    """Remove control chars, collapse whitespace, trim and cap length. May return ''."""
    text = strip_control_chars(raw)
    return _WHITESPACE.sub(" ", text).strip()[:MAX_SKILL_NAME_CHARS]


class SkillNormalizer:
    """Normalizes raw skill names against a list of canonical names.

    Matching order for each name:
      1. exact, case-insensitive match;
      2. fuzzy match (difflib, similarity >= `cutoff`) restricted to canonical
         names that start with the same letter and have a similar length. The
         first-letter guard stops look-alike technologies from merging
         (e.g. "Preact" -> "React"). Short names and names containing digits or
         dots are never fuzzy-matched (see MIN_FUZZY_CHARS);
      3. otherwise the cleaned raw name is kept: an unknown skill still carries
         signal about the user, so it is not dropped.
    """

    def __init__(self, canonical_names: Iterable[str], cutoff: float = FUZZY_CUTOFF) -> None:
        self._cutoff = cutoff
        # cleaned lowercase name -> canonical name or None (matching is pure, so memoizable).
        self._match_cache: dict[str, str | None] = {}
        # lowercase -> canonical; sorted so case-only duplicates resolve deterministically.
        self._by_lower: dict[str, str] = {}
        for name in sorted(canonical_names):
            self._by_lower.setdefault(name.lower(), name)
        self._by_initial: dict[str, list[str]] = {}
        for lower in self._by_lower:
            self._by_initial.setdefault(lower[:1], []).append(lower)

    @classmethod
    async def from_repository(
        cls, source: SkillNameSource, cutoff: float = FUZZY_CUTOFF
    ) -> "SkillNormalizer":
        """Build a normalizer from the skills table (one query)."""
        return cls(await source.list_active_names(), cutoff=cutoff)

    def match(self, raw_name: str) -> str | None:
        """Return the canonical name for `raw_name`, or None if there is no match."""
        return self._match_cleaned(clean_skill_name(raw_name))

    def _match_cleaned(self, cleaned: str) -> str | None:
        """Match an already-cleaned name; results are memoized per lowercase name."""
        lower = cleaned.lower()
        if not lower:
            return None
        if lower in self._match_cache:
            return self._match_cache[lower]
        result = self._by_lower.get(lower) or self._fuzzy_match(lower)
        self._match_cache[lower] = result
        return result

    def _fuzzy_match(self, lower: str) -> str | None:
        """Conservative difflib match; see the class docstring for the guards."""
        if len(lower) < MIN_FUZZY_CHARS or any(c.isdigit() or c == "." for c in lower):
            return None
        low, high = (
            len(lower) * (1 - FUZZY_LENGTH_TOLERANCE),
            len(lower) * (1 + FUZZY_LENGTH_TOLERANCE),
        )
        candidates = [c for c in self._by_initial.get(lower[:1], []) if low <= len(c) <= high]
        close = get_close_matches(lower, candidates, n=1, cutoff=self._cutoff)
        return self._by_lower[close[0]] if close else None

    def normalize(self, raw_name: str) -> str:
        """Canonical name if matched, else the cleaned raw name ('' if nothing is left)."""
        cleaned = clean_skill_name(raw_name)
        return self._match_cleaned(cleaned) or cleaned

    def normalize_all(self, raw_names: Sequence[str]) -> list[str]:
        """Normalize each name (same length and order as the input; blanks stay '')."""
        return [self.normalize(name) for name in raw_names]
