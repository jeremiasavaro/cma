"""
CV Extractor - Converts raw CV text into a structured user profile.

MVP: LLM extraction + dictionary normalization against the skills taxonomy.
Later: NER, embeddings, or a specialized extraction model.

Privacy: CV text and the extracted profile are personal data. This module logs
only lengths and counts, and its error messages never include CV content.
"""

import logging
from types import TracebackType
from typing import Any, get_args

from pydantic import ValidationError

from app.config import get_settings
from app.repositories.skill_repo import SkillRepository
from app.services.cv.normalizer import SkillNormalizer
from app.services.cv.schemas import Seniority, Skill, UserProfile
from app.services.llm.client import LLMClient
from app.services.llm.prompts import build_cv_extraction_prompt

logger = logging.getLogger(__name__)

ALLOWED_SENIORITY: tuple[str, ...] = get_args(Seniority)  # derived: one source of truth
DEFAULT_SENIORITY = "mid"

# Defensive caps on what the (untrusted) LLM may return.
MAX_SKILLS = 50  # mirrors the ingestion cap (_MAX_SKILLS_PER_JOB)
MAX_EXPERIENCE = 30
MAX_EDUCATION = 15
MAX_LIST_ITEMS = 30  # roles, languages, industries, skills_used per job


class CVExtractionError(Exception):
    """The CV could not be turned into a profile (e.g. the LLM output was invalid)."""


class CVInputError(CVExtractionError):
    """The CV text itself is unacceptable (empty after cleaning)."""


class CVTooLongError(CVInputError):
    """The CV text is longer than settings.CV_MAX_CHARS."""


def _nullable(json_type: str) -> dict[str, Any]:
    return {"type": [json_type, "null"]}


# JSON schema sent to the LLM (Groq strict structured outputs). Hand-written
# instead of derived from UserProfile.model_json_schema() because strict mode
# needs a very specific shape (every key required, additionalProperties false,
# no $ref/default) and pydantic's output uses anyOf/$defs/default. A unit test
# keeps this schema's keys in sync with the UserProfile model.
CV_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "skills",
        "experience",
        "roles",
        "education",
        "languages",
        "seniority",
        "industries",
        "management_experience",
    ],
    "properties": {
        "skills": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "years_experience"],
                "properties": {
                    "name": {"type": "string"},
                    # No minimum/maximum: not all strict modes accept them. The range is
                    # enforced (degrading to None) by Skill.years_experience instead.
                    "years_experience": _nullable("number"),
                },
            },
        },
        "experience": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "company",
                    "role",
                    "start_date",
                    "end_date",
                    "description",
                    "skills_used",
                ],
                "properties": {
                    "company": {"type": "string"},
                    "role": {"type": "string"},
                    "start_date": _nullable("string"),
                    "end_date": _nullable("string"),
                    "description": _nullable("string"),
                    "skills_used": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "roles": {"type": "array", "items": {"type": "string"}},
        "education": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["institution", "degree", "field_of_study", "end_date"],
                "properties": {
                    "institution": {"type": "string"},
                    "degree": _nullable("string"),
                    "field_of_study": _nullable("string"),
                    "end_date": _nullable("string"),
                },
            },
        },
        "languages": {"type": "array", "items": {"type": "string"}},
        "seniority": {"type": "string", "enum": list(ALLOWED_SENIORITY)},
        "industries": {"type": "array", "items": {"type": "string"}},
        "management_experience": {"type": "boolean"},
    },
}


def _coerce_seniority(value: Any) -> str:
    """Return a valid seniority, defaulting to "mid" for anything outside the allowed set.

    Degrading is deliberate: seniority is one field among many, and failing the
    whole extraction because the model wrote "Mid-Level" would throw away a
    good profile. "mid" is the neutral middle of the scale.
    """
    if isinstance(value, str) and value.strip().lower() in ALLOWED_SENIORITY:
        return value.strip().lower()
    logger.warning("LLM returned an invalid seniority; defaulting to %r", DEFAULT_SENIORITY)
    return DEFAULT_SENIORITY


def _cap[T](items: list[T], limit: int, label: str) -> list[T]:
    """Truncate `items` to `limit`, logging a warning with counts only (never content)."""
    if len(items) > limit:
        logger.warning("LLM returned %d %s; keeping the first %d", len(items), label, limit)
        return items[:limit]
    return items


def _merge_skills(skills: list[Skill]) -> list[Skill]:
    """Drop duplicate skill names (case-insensitive), keeping the largest years_experience."""
    merged: dict[str, Skill] = {}
    for skill in skills:
        if not skill.name:
            continue
        key = skill.name.lower()
        existing = merged.get(key)
        if existing is None:
            merged[key] = skill
        elif (skill.years_experience or 0) > (existing.years_experience or 0):
            existing.years_experience = skill.years_experience
    return list(merged.values())


def _dedupe_names(names: list[str]) -> list[str]:
    """Drop blank and case-insensitive duplicate names, keeping order."""
    seen: dict[str, str] = {}
    for name in names:
        if name:
            seen.setdefault(name.lower(), name)
    return list(seen.values())


class CVExtractor:
    """Extracts a structured profile from CV text.

    MVP: LLM + dictionary normalization.
    Later: NER, embeddings, specialized extraction model.

    Args:
        llm_client: LLM access. If omitted, the extractor creates its own LLMClient
            (and HTTP connection pool) and owns it: call `aclose()` when done. A
            client passed in stays owned by the caller and is never closed here.
        skill_repo: Source of the canonical skills taxonomy. Without it, skills
            are cleaned and de-duplicated but not matched to canonical names
            (a warning is logged), so production wiring should always pass it.
    """

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        skill_repo: SkillRepository | None = None,
    ) -> None:
        self._llm = llm_client if llm_client is not None else LLMClient()
        self._owns_llm = llm_client is None
        self._skill_repo = skill_repo

    async def __aenter__(self) -> "CVExtractor":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Release the LLM client's connection pool, but only if this extractor created it."""
        if self._owns_llm:
            await self._llm.close()

    @staticmethod
    def _prepare_input(cv_text: str) -> str:
        """Strip NULs and surrounding whitespace, then enforce non-empty and max length."""
        cleaned = cv_text.replace("\x00", "").strip()
        if not cleaned:
            raise CVInputError("CV text is empty")
        max_chars = get_settings().CV_MAX_CHARS
        if len(cleaned) > max_chars:
            raise CVTooLongError(f"CV text is {len(cleaned)} characters; the limit is {max_chars}")
        return cleaned

    async def extract(self, cv_text: str) -> UserProfile:
        """Parse CV text into a structured UserProfile.

        Pipeline: validate input -> build prompt -> LLM structured output ->
        Pydantic validation (the LLM reply is untrusted) -> cap list sizes ->
        normalize skills against the taxonomy.

        Args:
            cv_text: Raw CV text (any format the user pastes).

        Returns:
            UserProfile with skills, experience, roles, education,
            languages, seniority, industries, management_experience.

        Raises:
            CVInputError: CV is empty after cleaning.
            CVTooLongError: CV exceeds settings.CV_MAX_CHARS.
            CVExtractionError: The LLM reply does not fit the UserProfile model.
            LLMError: The LLM call itself failed (see app.services.llm.client).
        """
        cleaned = self._prepare_input(cv_text)
        result = await self._llm.structured_output(
            build_cv_extraction_prompt(cleaned),
            CV_EXTRACTION_SCHEMA,
            schema_name="cv_profile",
        )
        data = result.data

        data["seniority"] = _coerce_seniority(data.get("seniority"))
        try:
            profile = UserProfile.model_validate(data)
        except ValidationError as exc:
            # Pydantic's own message embeds the offending values (CV data), so
            # report only where and why validation failed. `from None` also
            # keeps the original exception out of tracebacks.
            problems = ", ".join(
                f"{'.'.join(str(p) for p in err['loc'])} ({err['type']})" for err in exc.errors()
            )
            raise CVExtractionError(f"LLM output failed validation: {problems}") from None

        await self._finalize(profile)
        logger.info(
            "CV extracted: input_chars=%d skills=%d experience=%d education=%d total_tokens=%s",
            len(cleaned),
            len(profile.skills),
            len(profile.experience),
            len(profile.education),
            result.usage.total_tokens if result.usage else "unknown",
        )
        return profile

    async def _finalize(self, profile: UserProfile) -> None:
        """Normalize skills, then cap list sizes (in place).

        Skills are capped AFTER normalize + merge + dedupe, so duplicates and
        blanks cannot crowd out distinct skills. Normalization is memoized per
        name, so processing the full LLM reply stays cheap.
        """
        profile.experience = _cap(profile.experience, MAX_EXPERIENCE, "experience entries")
        profile.education = _cap(profile.education, MAX_EDUCATION, "education entries")
        profile.roles = _cap(profile.roles, MAX_LIST_ITEMS, "roles")
        profile.languages = _cap(profile.languages, MAX_LIST_ITEMS, "languages")
        profile.industries = _cap(profile.industries, MAX_LIST_ITEMS, "industries")

        normalizer = await self._load_normalizer()
        for skill in profile.skills:
            skill.name = normalizer.normalize(skill.name)
        profile.skills = _cap(_merge_skills(profile.skills), MAX_SKILLS, "skills")
        for record in profile.experience:
            names = _dedupe_names(normalizer.normalize_all(record.skills_used))
            record.skills_used = _cap(names, MAX_LIST_ITEMS, "skills_used entries")

    async def _load_normalizer(self) -> SkillNormalizer:
        """Build a normalizer from the skills table (empty taxonomy if no repo was given)."""
        if self._skill_repo is None:
            logger.warning("CVExtractor has no skill repository: skills will not be matched")
            return SkillNormalizer([])
        return await SkillNormalizer.from_repository(self._skill_repo)

    async def normalize_skills(self, raw_skills: list[str]) -> list[Skill]:
        """Map extracted skill names to the normalized skills taxonomy.

        Uses the skills table as a dictionary for canonical names: exact
        case-insensitive match, then conservative fuzzy match (difflib, >= 0.85; only for
        longer names without digits or dots).
        A name with no match is kept with its cleaned raw text: an unknown
        skill is still signal about the user (the taxonomy is incomplete).
        Blank names are dropped and duplicates collapsed.

        Args:
            raw_skills: Skill names as extracted from free text (unnormalized).

        Returns:
            List of Skill objects with canonical names (years_experience unset).
        """
        normalizer = await self._load_normalizer()
        names = _cap(_dedupe_names(normalizer.normalize_all(raw_skills)), MAX_SKILLS, "skills")
        return [Skill(name=name) for name in names]
