"""JSON schema sent to the LLM to extract a CV profile (kept in sync with UserProfile by a test)."""

from typing import Any

from app.services.cv.schemas import ALLOWED_SENIORITY


def _nullable(json_type: str) -> dict[str, Any]:
    """JSON schema type that also accepts null."""
    return {"type": [json_type, "null"]}


# Hand-written for Groq strict mode (all keys required, no extra properties, no $ref/default).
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
                    # No minimum/maximum here: Skill.years_experience enforces the range.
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
