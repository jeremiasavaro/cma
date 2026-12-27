# Market - The "market slice" for a target role

Given a target role (for example "Backend Engineer"), this folder returns two things:

1. The recent job postings that look like that role.
2. How much demand each skill has within those postings.

We call that the **market slice**. It is read-only: **it does not write to the database
or touch ingestion** (ingestion is what loads the postings; this only queries them).

## Files

| File | What it's for |
|------|---------------|
| `service.py` | The entry point: `MarketService.get_market_slice(...)`. Combines search + demand and returns a `MarketSlice` |
| `job_search.py` | Finds the postings that match the role and the filters. **It is the only file that knows how matching is done** |
| `demand.py` | Counts what fraction of the postings asks for each skill. It is pure code: it does not use the database |
| `schemas.py` | The input and output Pydantic models (`MarketCriteria`, `MatchedJob`, `JobSearchResult`, `SkillDemand`, `MarketSlice`) |
| `__init__.py` | Re-exports the public API with lazy imports (PEP 562), same as `cv/` and `llm/`: importing `demand` or `schemas` does not load SQLAlchemy |

## Flow

```
role + location? + work_mode? + skills?
 1. MarketCriteria                          (schemas.py)
 2. job_search.search_jobs(session, criteria)
      ├─ filters by the 30-day window
      ├─ the title must contain the role's keywords
      ├─ applies the optional filters (location, work mode, skills)
      └─ returns the postings (with their skills) + how many matched in total
 3. demand.compute_skill_demand(postings)   counts skills over those postings
 ──► MarketSlice
```

The database session is injected in the constructor (`MarketService(session)`), same as in the
repositories. The service only runs queries: it does not `commit` (the project rule is that the
transaction boundary is managed by whoever created the session, see `app/repositories/base.py`).

## MVP keyword matching (and its limits)

Current rules, all inside `job_search.py`:

- The role is lowercased and split into words ("Senior Backend Engineer" → `backend`, `engineer`).
- **Level or filler words are ignored** (`senior`, `sr`, `junior`, `jr`, `mid`, `lead`, `staff`,
  `principal`, `and`, `of`, `the`, `a`): a "Backend Engineer" posting works just as well for someone looking for
  "Senior Backend Engineer". If the role has *only* those words (e.g. "Senior"), they are used anyway so
  we don't end up asking for nothing.
- **All** remaining words must appear in the title (AND), case-insensitively
  (`ILIKE '%word%'`). Wildcard characters (`%`, `_`) typed by the user are escaped.
- If the role has no useful word (symbols only), the result is empty; never "all the postings".
- Optional filters, always combined with AND:
  - `location`: the text appears within `Job.location` (it is free text: "Remote - Americas",
    "Buenos Aires, Argentina").
  - `work_mode`: equal to `remote`, `hybrid` or `onsite` (case-insensitive).
  - `skills`: the posting has **at least one** of those skills. The model has `JobSkill.is_required`,
    but ingestion never sets it today, so "has the skill" means "is linked to the posting".
- Up to 1000 postings are returned, ordered by `posted_at` descending (those without `posted_at`
  go last) and, on ties, by `id`. They are **not** ordered by `last_seen_at`. `total_count` always says
  how many matched in total; if it is greater than those returned, the statistics are computed over the
  returned ones (`sample_size`).
- Input limits (`MarketCriteria`): `role`, `location` and `work_mode` up to 200 characters; up to 50
  skills of up to 100 characters each; at most the first 10 useful words of the role are used.
  Texts are trimmed (`strip`): a blank `location`, `work_mode` or skills mean "no filter" and
  a blank `role` is invalid. Validation errors do not echo the received text.
- **If a `skills` filter is passed, the demand is conditional on that filter.** All returned
  postings have at least one of those skills, so the filter's skills show up near 100%
  by construction. Whoever consumes `demand` must know this: it is not the role's overall demand.

**Known limits** (this is the most important part to know):

- **There is no semantic matching.** "Desarrollador Backend" does **not** find "Backend Engineer", nor does
  "Software Engineer (Python)" find "Backend Developer". It is text only. Semantic search
  with embeddings is planned for subphase 14.B.2 (issue #8).
- Since it is substring search, very short words give false positives (`go` appears in
  "Google" or "Mongo"), and "engineer" also matches "Engineering".
- Synonyms and translations are not recognized.
- `.NET` is split as `net` (the leading dot is dropped), and `net` can match titles that
  have nothing to do with it (`Internet`, `Network`).
- Skill links ignore `JobSkill.confidence` and `JobSkill.source`: they all count the same.

**Why all of this is isolated in `job_search.py`:** when embeddings-based search arrives, that
file gets replaced and nothing else. Its contract is: `search_jobs(session, criteria, as_of=None)` →
`JobSearchResult` (list of `MatchedJob` + `total_count`). Neither `service.py`, nor `demand.py`, nor the
schemas know that keywords are used today.

## 30-day window

Only postings with `Job.last_seen_at >= cutoff` count, where the cutoff is today's UTC midnight
minus 30 days. It is the same rule (and the same `DEFAULT_RECENCY_DAYS` constant) used by
`app/ingestion/snapshots/manager.py`, so this slice and the daily snapshots count the same
postings. `last_seen_at` is the last time ingestion saw the posting in the API; if a posting
disappears, after 30 days it stops counting and doesn't inflate the statistics forever. The result carries
`since` (the cutoff used) and `recency_days` (reported by `search_jobs`, not the service) so it is known what
period the numbers refer to.

**`as_of` only moves the window's cutoff; it is NOT a historical snapshot.** With `as_of` in the past, the
cutoff for that date is computed, but postings whose `last_seen_at` is later than `as_of` are still visible
(the table stores only the latest state of each posting). For real history there are the snapshots.

## Skill demand

For each skill: how many of the found postings ask for it (`job_count`) and what fraction that is
(`frequency`, between 0 and 1). A skill repeated within a single posting counts only once. The
order is always the same: highest frequency first, and on ties, by name.

**Why each number travels with its sample size (`sample_size`):** "80% of the postings ask for
Python" means very different things with 5 postings versus 500. Without the sample size a
percentage looks like a fact when it may be noise. That's why `SkillDemand` and `MarketSlice` always
include `sample_size`, and the layer that displays the results can warn when the sample is small.
If there are no postings, `sample_size` is 0 and the skill list stays empty (no division by zero).
