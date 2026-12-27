# Matching - How well a profile fits the market

It receives two things that are already built:

1. The **CV profile** (`UserProfile`, from `app/services/cv`).
2. The **market slice** (`MarketSlice`, from `app/services/market`).

And it returns a `MatchResult` with the fit score and the list of missing skills.

It is a **pure** service: it uses no database, no LLM, no network. It only receives objects and returns
objects, so it can be tested with nothing running.

## Files

| File | What it's for |
|------|---------------|
| `service.py` | The entry point: `compute_match(profile, market)` |
| `skill_match.py` | Splits the market's skills into "the ones I have" and "the ones I'm missing" |
| `scoring.py` | The `current` and `potential` formulas, and the confidence |
| `gaps.py` | Orders the missing skills and assigns them `importance` and `priority` |
| `schemas.py` | The output models: `MatchResult` and `SkillGapItem` |
| `__init__.py` | Re-exports the public API with lazy imports (PEP 562), same as `cv/`, `llm/` and `market/` |

## How names are compared

The comparison key (`canonical()`) normalizes the text with NFKC, strips surrounding whitespace and
applies case folding (`casefold`). So `"python"` = `"Python"`, `"STRASSE"` = `"Straße"` and
`"Café"` is equal whether the é is composed or decomposed. There is no approximate matching.

- The market's names are whatever is stored in the job-skill links. **They are not guaranteed
  to arrive normalized** upstream; that's why this service defends itself by deduplicating.
- The user's skills that don't appear in the market are ignored: they neither add nor subtract.
- A skill whose name becomes empty after normalization is **discarded on both sides**: it never matches nor
  is it a gap.

### Market duplicates

The market's skills are deduplicated **once** by canonical name (`dedupe_market`),
keeping the one with the highest frequency (on ties, the lexicographically smaller name). That deduplicated view is used
for everything: the coverage's numerator and denominator, gaps and `potential`. That is the invariant: the
numerator never counts something the denominator doesn't count.

## The formulas

**current** = sum of the frequencies of the market skills I have ÷ sum of the frequencies of
ALL the market skills.

Example: the market asks for Python 70%, Docker 55%, Kubernetes 30%. I have Python and Docker:

```
current = (70 + 55) / (70 + 55 + 30) = 125 / 155 = 0.81
```

**potential** = the same calculation, but assuming I learn the **5 most in-demand missing
skills**. If every gap were closed it would always be 1.0 (which tells you nothing), so the top 5 is used
as a realistic learning horizon. With fewer than 5 gaps, all of them count.

**breakdown** has a single component today, `{"skills": current}` (key `BREAKDOWN_SKILLS`). It is a dictionary so more
can be added (experience, seniority) without breaking the format.

## No usable data

There is "no usable data" if `sample_size == 0`, **or** the market has no skills, **or** no
skill has frequency > 0. In that case, regardless of `sample_size`:
`current = 0.0`, `potential = 0.0`, `breakdown = {"skills": 0.0}`, `skill_gaps = []` and
`confidence = "low"`. There is never a division by zero.

**Contract for whoever consumes the result:** `confidence = low` **AND** `skill_gaps` empty **AND**
`current = 0.0` ⇒ there is no usable data, it is **not** a bad candidate.

## Confidence

It is computed in a single place, `confidence_for(sample_size, has_data)`, and every path uses it.
It depends on how many postings back the statistics (`sample_size`):

| Case | confidence |
|------|------------|
| No usable data (exception, wins over the rest) | `low` |
| `sample_size` >= 100 | `high` |
| `sample_size` >= 30 | `medium` |
| `sample_size` < 30 | `low` |

## Gaps: `importance` vs `priority`

Gaps come out ordered by descending frequency and, on ties, by ascending canonical name.
Skills with frequency 0 are not gaps. The list **has no cap**: limiting it is the API
layer's job (only `potential` uses the top 5).

- `importance` is a label by frequency: `high` >= 0.5, `medium` >= 0.25, `low` the rest.
- `priority` is a number (0..1). Today it equals `market_frequency`.

They are **separate fields on purpose**: later on `priority` will weight demand by the
learning effort (estimated by the LLM, subphase 14.E) and that way the schema won't break.
`estimated_learning_weeks` is reserved for that estimate and today is always `None`.

## Known limits

- **Seniority and years of experience don't weigh in yet.** Only whether you have the skill or not counts.
  `breakdown` is designed to add those components.
- **All skill mentions count the same.** Today "required" is not distinguished from "nice to have"
  because `JobSkill.is_required` is never filled in during ingestion (GitHub issue, related to #20).
- **`estimated_learning_weeks` is always `None`** until the LLM pass.
