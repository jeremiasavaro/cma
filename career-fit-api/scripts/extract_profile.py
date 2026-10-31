"""
Manual CV extraction CLI - smoke-test the CV -> structured profile pipeline.

Reads a CV from a .pdf or .txt file, sends its text to the LLM (Groq) through
`CVExtractor`, and prints the resulting profile:

    uv run python scripts/extract_profile.py cv/cv.pdf
    uv run python scripts/extract_profile.py cv/cv.pdf --json > profile.json

The heavy lifting (prompt, LLM call, validation, skill normalization) lives in
app/services/cv/ — this script only extracts the text, wires the pieces
together, configures console logging (scripts own their logging setup; app
modules never call basicConfig) and prints the result. Stats go to stdout,
errors to stderr. Exit code 0 on success, 1 on failure.

Privacy: the CV text is sent to the LLM provider. The script never echoes the
CV text itself; summary mode prints only counts, skill names, roles and token
usage.
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

# Allow running as a plain script (`python scripts/extract_profile.py`): Python puts
# scripts/ on sys.path, not the project root, so `import app` needs this.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import close_db, get_engine, get_session_factory  # noqa: E402
from app.repositories.skill_repo import SkillRepository  # noqa: E402
from app.services.cv.extractor import CVExtractionError, CVExtractor  # noqa: E402
from app.services.cv.schemas import UserProfile  # noqa: E402
from app.services.llm.client import (  # noqa: E402
    LLMClient,
    LLMConfigurationError,
    LLMError,
    LLMTransientError,
    LLMTruncatedError,
)
from app.services.llm.schemas import TokenUsage  # noqa: E402

logger = logging.getLogger("scripts.extract_profile")

SUPPORTED_EXTENSIONS = (".pdf", ".txt")
DB_PROBE_TIMEOUT_SECONDS = 10.0  # don't hang forever if the database host is unreachable


class InputFileError(Exception):
    """The CV file cannot be used (missing, wrong type, or no readable text)."""


def build_parser() -> argparse.ArgumentParser:
    """The CLI surface: the CV file plus output/verbosity switches."""
    parser = argparse.ArgumentParser(
        prog="extract_profile.py",
        description="Extract a structured profile from a CV (.pdf or .txt) using the LLM.",
    )
    parser.add_argument("path", help="Path to the CV file (.pdf or .txt)")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the full extracted profile as JSON (default: a readable summary)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="DEBUG-level logging (shows HTTP retries and normalization details)",
    )
    return parser


def read_cv_text(path: Path) -> str:
    """Return the plain text of a .pdf or .txt CV.

    PDFs go through pypdf (text layer only: a scanned image-only PDF has no
    text and is rejected with a clear message). Raises InputFileError for a
    missing file, an unsupported extension, or a file with no readable text.
    """
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise InputFileError(
            f"Unsupported file type {path.suffix or '(no extension)'!r}: "
            f"use one of {', '.join(SUPPORTED_EXTENSIONS)}"
        )
    if not path.is_file():
        raise InputFileError(f"File not found: {path}")

    if suffix == ".txt":
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError

        try:
            reader = PdfReader(path)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except (PyPdfError, OSError) as exc:
            raise InputFileError(f"Could not read the PDF: {exc}") from exc

    if not text.strip():
        raise InputFileError(
            "No text found in the file (a scanned/image-only PDF has no text layer; "
            "use a text-based PDF or a .txt export)"
        )
    return text


async def _open_skill_repo() -> SkillRepository | None:
    """Build a SkillRepository over a real DB session, or None if the DB is unusable.

    The skills table only improves skill-name normalization, so an unreachable
    database (or a missing/unmigrated skills table) is a warning, not a failure.
    The probe query runs here so the failure surfaces now rather than mid-extraction.
    """
    # The app engine echoes every SQL statement when DEBUG=true in .env; that would
    # bury this script's output, so silence it (the engine is created lazily by the call).
    get_engine().sync_engine.echo = False
    session = get_session_factory()()
    repo = SkillRepository(session)
    try:
        names = await asyncio.wait_for(repo.list_active_names(), DB_PROBE_TIMEOUT_SECONDS)
    except Exception as exc:  # DNS, refused connection, auth, missing table, timeout...
        await session.close()
        # Only the exception class: SQLAlchemy messages can embed the DB URL/credentials.
        logger.warning(
            "Database unavailable (%s): skills will NOT be normalized against the taxonomy",
            type(exc).__name__,
        )
        return None
    if not names:
        logger.warning("The skills table is empty: skills will not match the taxonomy")
    return repo


async def run(text: str) -> tuple[UserProfile, TokenUsage]:
    """Extract a profile from CV text; returns the profile and the call's token usage.

    CVExtractor.extract() returns only the profile, so this script creates the
    LLMClient itself (the extractor then leaves closing it to us). One extraction
    is exactly one LLM call, so the client's running total equals that call's usage.
    """
    repo = await _open_skill_repo()
    try:
        async with LLMClient() as llm, CVExtractor(llm_client=llm, skill_repo=repo) as extractor:
            profile = await extractor.extract(text)
            return profile, llm.total_usage
    finally:
        if repo is not None:
            await repo.session.close()
        await close_db()


def format_summary(profile: UserProfile, usage: TokenUsage) -> str:
    """Human-readable summary of a profile (counts and names only, never CV text)."""
    skill_names = ", ".join(skill.name for skill in profile.skills) or "-"
    lines = [
        "Profile extracted:",
        f"  seniority:   {profile.seniority}",
        f"  management:  {'yes' if profile.management_experience else 'no'}",
        f"  skills:      {len(profile.skills)}",
        f"  experience:  {len(profile.experience)}",
        f"  education:   {len(profile.education)}",
        f"  languages:   {len(profile.languages)}",
        "",
        f"Skills: {skill_names}",
        f"Roles: {', '.join(profile.roles) or '-'}",
        "",
        "Token usage:",
        f"  prompt:     {usage.prompt_tokens}",
        f"  completion: {usage.completion_tokens}",
        f"  total:      {usage.total_tokens}",
    ]
    return "\n".join(lines)


def _configure_logging(verbose: bool) -> None:
    """Console logging for the whole pipeline; -v flips it to DEBUG."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def _fail(message: str) -> int:
    """Print an error to stderr and return the failure exit code."""
    print(f"Error: {message}", file=sys.stderr)  # noqa: T201
    return 1


def main(argv: list[str] | None = None) -> int:
    """Parse flags, read the CV, run the extraction, print the result.

    Returns the process exit code: 0 on success, 1 on any failure.
    """
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)

    try:
        text = read_cv_text(Path(args.path))
    except InputFileError as exc:
        return _fail(str(exc))

    logger.info("Read CV: %d characters", len(text))  # length only, never content
    try:
        profile, usage = asyncio.run(run(text))
    except LLMConfigurationError:
        return _fail(
            "LLM_API_KEY is not set. Add it to your .env file "
            "(free key at https://console.groq.com)."
        )
    except LLMTruncatedError:
        return _fail(
            "The model's reply was cut off before finishing. "
            "Try raising LLM_MAX_TOKENS in .env (e.g. 12000)."
        )
    except LLMTransientError as exc:
        if exc.retry_after:
            return _fail(
                f"The LLM provider is rate-limiting us. Wait ~{exc.retry_after:.0f}s and retry."
            )
        return _fail(f"The LLM provider is temporarily unavailable ({exc}). Try again shortly.")
    except (LLMError, CVExtractionError) as exc:
        return _fail(str(exc))
    except Exception as exc:
        logger.exception("Unexpected failure")
        return _fail(f"Unexpected failure: {type(exc).__name__}")

    print(profile.model_dump_json(indent=2) if args.json else format_summary(profile, usage))  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
