"""CV processing: extract a structured profile from CV text and normalize its skills."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.cv.errors import CVExtractionError, CVInputError, CVTooLongError
    from app.services.cv.extractor import CVExtractor
    from app.services.cv.normalizer import SkillNormalizer
    from app.services.cv.schemas import Education, ExperienceRecord, Seniority, Skill, UserProfile

__all__ = [
    "CVExtractionError",
    "CVExtractor",
    "CVInputError",
    "CVTooLongError",
    "Education",
    "ExperienceRecord",
    "Seniority",
    "Skill",
    "SkillNormalizer",
    "UserProfile",
]

_SUBMODULES = {
    "CVExtractionError": "errors",
    "CVInputError": "errors",
    "CVTooLongError": "errors",
    "CVExtractor": "extractor",
    "SkillNormalizer": "normalizer",
    "Education": "schemas",
    "ExperienceRecord": "schemas",
    "Seniority": "schemas",
    "Skill": "schemas",
    "UserProfile": "schemas",
}


def __getattr__(name: str) -> Any:
    """Lazy re-exports: importing a light submodule (e.g. schemas) must not load the LLM stack."""
    if name not in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{_SUBMODULES[name]}"), name)
    globals()[name] = value
    return value
