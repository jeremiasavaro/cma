"""Typed errors raised by the CV extractor."""


class CVExtractionError(Exception):
    """The CV could not be turned into a profile (e.g. the LLM output was invalid)."""


class CVInputError(CVExtractionError):
    """The CV text itself is unacceptable (empty after cleaning)."""


class CVTooLongError(CVInputError):
    """The CV text is longer than settings.CV_MAX_CHARS."""
