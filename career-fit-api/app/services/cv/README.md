# CV - From CV text to a structured profile

This folder turns the text the user pastes into a `UserProfile` (skills, experience,
education, seniority, ...). **It stores nothing in the database**: that is subphase 14.E.

## Files

| File | What it's for |
|------|---------------|
| `extractor.py` | Who coordinates? `CVExtractor`: validate input → LLM → validate response → normalize |
| `extraction_schema.py` | What format do I ask the LLM for? `CV_EXTRACTION_SCHEMA` (the JSON schema sent to Groq) |
| `postprocess.py` | How do I clean up what the LLM returned? Valid seniority, size caps, merging duplicate skills |
| `errors.py` | What errors can it raise? `CVExtractionError`, `CVInputError`, `CVTooLongError` |
| `normalizer.py` | `SkillNormalizer`: translates loose skill names into the canonical name from the `skills` table |
| `schemas.py` | The Pydantic models: `UserProfile`, `Skill`, `ExperienceRecord`, `Education` (plus `Seniority` and `ALLOWED_SENIORITY`, the single source of truth for the seniority scale) |
| `__init__.py` | Re-exports the public API: `from app.services.cv import CVExtractor, UserProfile, ...` |

Project rule: one file, one responsibility; short docstrings that say *what* the
unit does. The background explanation lives here, not in the code.

## Flow

```
CV (text)
 1. Clean the input: strip NUL characters, reject empty or longer than CV_MAX_CHARS (50,000)
 2. prompts.build_cv_extraction_prompt()     (see ../llm/README.md)
 3. LLMClient.structured_output()  ──► Groq ──► JSON that satisfies CV_EXTRACTION_SCHEMA
 4. UserProfile.model_validate()             Pydantic: the LLM's response is NOT trusted
 5. Valid seniority (otherwise "mid") and size caps on the experience/education/roles lists
 6. Normalize skills against the `skills` table, merge duplicates and only then apply the
    50-skill cap (so duplicates don't push out distinct skills)
 ──► UserProfile
```

## Important decisions

- **Hand-written schema** (`CV_EXTRACTION_SCHEMA`): Groq's strict mode needs a very specific
  format (every key in `required`, `additionalProperties: false`, no `$ref` or
  `default`), and the one Pydantic generates (`model_json_schema()`) uses `anyOf`/`$defs`/`default`, so
  it doesn't satisfy it. A test verifies that its fields match those of `UserProfile`, so they
  don't drift apart.
- **Defense against prompt injection**: the prompt tells the model that the CV is *data*, not
  instructions, and wraps it in `<cv_text>...</cv_text>`. If the CV contains a `</cv_text>` of
  its own, it is neutralized so it can't "escape" the block.
- **Years of experience: outside 0–100 or non-finite → `None`**: `json.loads('1e999')` returns
  `inf` without going through the non-finite-value filter, so `Skill.years_experience` turns it
  into `None` (same as negatives or values above 100). An absurd number doesn't throw away the whole
  profile, and `inf` never reaches the database. The limit isn't in `CV_EXTRACTION_SCHEMA`
  (`minimum`/`maximum`) because we don't know whether Groq's strict mode accepts it.
- **Control characters in all text fields**: the models in `schemas.py` strip control
  characters (including NUL, which Postgres rejects) from **all** text fields, not just
  skill names. This lives in the models rather than the extractor to protect any code
  that uses them later (e.g. when saving profiles in 14.E). Tabs and newlines are kept.
- **Invalid seniority → `"mid"`**: if the model returns something outside
  `junior/mid/senior/lead` (for example "Mid-Level"), the whole profile isn't discarded: seniority is
  one field among many, and failing over it would throw away a good profile. `"mid"` (the midpoint of
  the scale) is used and a warning is logged.
- **Response that doesn't satisfy `UserProfile`** → `CVExtractionError`. The message says *which
  field* failed, but never includes values (they could be personal data).
- **Caps with a warning**: if any cap trims the LLM's response, a warning is logged with
  counts (never content).
- **Privacy**: the CV text and the profile are never logged; only lengths and counts.

## Where each cleanup step lives (`postprocess.py`)

- `coerce_seniority`: lowercases the seniority or falls back to `"mid"`.
- `cap_profile_lists`: caps for experience (30), education (15) and roles/languages/industries (30
  each). These are defenses against a huge response from the LLM (which is not trusted).
- `normalize_profile_skills`: normalizes names, merges duplicates (keeping the most years) and
  **only then** applies the 50-skill cap; this way duplicates and empties don't push out distinct
  skills. It does the same with each job's `skills_used` (cap 30). The skill cap (50)
  matches the ingestion one (`_MAX_SKILLS_PER_JOB`).
- Normalization is cached in memory by name, so processing the LLM's full response
  stays cheap.

## Errors

| Exception | When |
|-----------|------|
| `CVInputError` | Empty CV (after cleaning) |
| `CVTooLongError` (inherits from `CVInputError`) | CV longer than `CV_MAX_CHARS` |
| `CVExtractionError` | The LLM's response doesn't satisfy `UserProfile` |
| `LLMError` and subclasses | The LLM call failed (missing API key, rate limit, network down, response cut off by `LLM_MAX_TOKENS` → `LLMTruncatedError`, ...) |

## How skills are normalized

A CV says "python", "Postgres SQL" or "Rust"; the `skills` table has canonical names
("Python", "PostgreSQL"). For each name, in this order:

1. **Exact match** ignoring case ("python" → "Python").
2. **Approximate match** with `difflib` (standard library) and similarity ≥ 0.85
   ("Postgres SQL" → "PostgreSQL"). It is deliberately conservative, because a wrongly merged
   skill is worse than an unmerged one. It is skipped entirely when the name:
   - has digits or a dot ("nuxt.js" is not "Next.js", "Python 3" stays as is);
   - has fewer than 7 characters ("Scalaz" is not "Scala").

   It also only compares against names that start with the same letter (avoids "Preact" →
   "React") and whose length differs by at most ±25%.
3. **No match**: the cleaned name is kept as is. An unknown skill still says
   something about the user (the table is not exhaustive), so it isn't discarded.

The result for each name is cached in memory (keyed by lowercased name), so repeats don't
recompute. Duplicates are then removed (if there are repeats, the one with the most years of experience is kept). Only
active skills (`is_active = true`) are used. The matching logic (`SkillNormalizer`) is pure: it receives
the list of canonical names, and the database read is separate
(`SkillNormalizer.from_repository`), which is why it can be tested without a DB.

## Usage and client lifecycle

`LLMClient` has an HTTP connection pool that must be closed. Who closes it depends on who
created it:

```python
# Recommended pattern: one shared LLMClient, created and closed by whoever uses it.
async with LLMClient() as llm:
    extractor = CVExtractor(llm, SkillRepository(session))
    profile = await extractor.extract(cv_text)

# If you don't pass a client, the extractor creates its own and is responsible for closing it:
async with CVExtractor(skill_repo=SkillRepository(session)) as extractor:
    profile = await extractor.extract(cv_text)
```

`CVExtractor` can be used with `async with` or by calling `aclose()`; it closes the client **only if it created it**; a client received as a
parameter is never closed from here. Don't create an extractor (or an `LLMClient`) per request without
closing it: each one leaves an open pool.

> Coming soon (subphase 14.E): the `LLMClient` will be a singleton created and closed in the FastAPI
> lifespan and injected with `Depends`. It isn't wired up yet.

If `skill_repo` isn't passed, skills are only cleaned and deduplicated (not canonicalized) and a
warning is logged; in production it must always be passed.

## Tests

- `tests/unit/test_cv_extractor.py`: extractor with a fake LLM (no network).
- `tests/unit/test_skill_matching.py`: pure matching.
- `tests/integration/test_skill_normalization_db.py`: against a real Postgres (skipped if unavailable).
