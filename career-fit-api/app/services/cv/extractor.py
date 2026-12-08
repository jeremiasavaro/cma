"""CV extractor: turns raw CV text into a UserProfile. Logs lengths and counts, never CV content."""

import logging
from types import TracebackType
from typing import Any

from pydantic import ValidationError

from app.config import get_settings
from app.repositories.skill_repo import SkillRepository
from app.services.cv.errors import CVExtractionError, CVInputError, CVTooLongError
from app.services.cv.extraction_schema import CV_EXTRACTION_SCHEMA
from app.services.cv.normalizer import SkillNormalizer
from app.services.cv.postprocess import (
    MAX_SKILLS,
    cap,
    cap_profile_lists,
    coerce_seniority,
    dedupe_names,
    normalize_profile_skills,
)
from app.services.cv.schemas import Skill, UserProfile
from app.services.llm.client import LLMClient
from app.services.llm.prompts import build_cv_extraction_prompt

logger = logging.getLogger(__name__)

# Errors stay importable from here for code that imported them from the extractor module.
__all__ = ["CVExtractionError", "CVExtractor", "CVInputError", "CVTooLongError"]


class CVExtractor:
    """Extracts a structured profile from CV text using the LLM plus skill normalization.

    Args:
        llm_client: LLM access. If omitted, the extractor creates and owns its own
            LLMClient (call `aclose()` when done); a client passed in is never closed here.
        skill_repo: Source of the canonical skills taxonomy. Without it, skills are
            cleaned and de-duplicated but not matched (a warning is logged).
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
        """Parse CV text into a UserProfile: validate input, ask the LLM, validate, normalize.

        Raises:
            CVInputError: CV is empty after cleaning.
            CVTooLongError: CV exceeds settings.CV_MAX_CHARS.
            CVExtractionError: The LLM reply does not fit the UserProfile model.
            LLMError: The LLM call itself failed (see app.services.llm.errors).
        """
        cleaned = self._prepare_input(cv_text)
        result = await self._llm.structured_output(
            build_cv_extraction_prompt(cleaned),
            CV_EXTRACTION_SCHEMA,
            schema_name="cv_profile",
        )
        profile = self._validate_profile(result.data)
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

    @staticmethod
    def _validate_profile(data: dict[str, Any]) -> UserProfile:
        """Fix seniority, then validate the LLM dict as a UserProfile (the reply is untrusted)."""
        data["seniority"] = coerce_seniority(data.get("seniority"))
        try:
            return UserProfile.model_validate(data)
        except ValidationError as exc:
            # Report only where and why it failed: Pydantic's own message embeds CV values.
            problems = ", ".join(
                f"{'.'.join(str(p) for p in err['loc'])} ({err['type']})" for err in exc.errors()
            )
            raise CVExtractionError(f"LLM output failed validation: {problems}") from None

    async def _finalize(self, profile: UserProfile) -> None:
        """Cap list sizes, then normalize skills against the taxonomy (in place)."""
        cap_profile_lists(profile)
        normalizer = await self._load_normalizer()
        normalize_profile_skills(profile, normalizer)

    async def _load_normalizer(self) -> SkillNormalizer:
        """Build a normalizer from the skills table (empty taxonomy if no repo was given)."""
        if self._skill_repo is None:
            logger.warning("CVExtractor has no skill repository: skills will not be matched")
            return SkillNormalizer([])
        return await SkillNormalizer.from_repository(self._skill_repo)

    async def normalize_skills(self, raw_skills: list[str]) -> list[Skill]:
        """Map raw skill names to canonical Skill objects (unknown names kept, blanks dropped)."""
        normalizer = await self._load_normalizer()
        names = cap(dedupe_names(normalizer.normalize_all(raw_skills)), MAX_SKILLS, "skills")
        return [Skill(name=name) for name in names]
