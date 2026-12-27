# Salary — What the jobs in a market slice pay

Given the jobs the market service (14.B) found for a target role, this package answers:
**how much do those jobs pay?** It returns annual-USD percentiles (p25 / median / p75)
with a confidence level, or `None` when no job in the slice published a salary.

## Flow

```
MarketSlice (14.B)          salary_observations (ingestion, step 12)
   job ids ────────┐           │ annualized amounts, one row per (job, source)
                   ▼           ▼
          observations.py — one SELECT, one value per job
                   │
                   ▼
          stats.py — percentiles + confidence (pure math)
                   │
                   ▼
          SalaryEstimate | None
```

## Components

- **`schemas.py`** — `SalaryEstimate` (p25/median/p75, confidence, sample_size) with a
  validator enforcing `p25 <= median <= p75`. No `0` salaries can exist (`gt=0`).
- **`observations.py`** — the only module that touches the database. One column-only
  SELECT over `salary_observations` for the slice's job ids (capped at 1000, mirroring
  the market cap; ids past the cap are ignored). It only aggregates rows that are
  actually comparable: `currency == "USD"` (ingestion annualizes amounts but does NOT
  convert currencies — no FX source yet) and `confidence > 0.5` (the normalizer flags
  non-annualizable periods at 0.5 or below). A EUR or "per fortnight" posting is
  excluded rather than silently counted as annual USD.
- **`stats.py`** — pure math: `percentiles()` (linear interpolation via
  `statistics.quantiles(n=4, method="inclusive")`), `confidence_for()` and
  `compute_estimate()`. Importing it never loads SQLAlchemy (guarded by a test).
- **`service.py`** — `SalaryService.estimate(market_slice)`, the thin facade 14.E will call.

## One value per job (no double counting)

A job can have several salary observations — one per `source` ("posted", "estimated",
"glassdoor", ...). If all of them entered the percentiles, a job with 3 sources would
weigh 3 times more than a job with 1, and the statistics would reflect *who has more
data*, not *what jobs pay*. So:

1. Each observation reduces to one number. An observation with exactly one bound
   ("from $80k") is unusable — a floor or ceiling is not an estimate — even though
   ingestion copies that bound into `median_salary`, which is why the shape of the
   bounds is checked, not just the median. Otherwise: `median_salary` if present,
   else the `(min + max) / 2` midpoint.
2. Each job keeps one usable observation: highest `confidence`, newest `updated_at` on ties.
3. Non-positive values are discarded (poison guard).

Today Freehire provides a single `"posted"` source, so in practice every job has at most
one observation — the rule exists so adding a second source later cannot skew the stats.

## Worked example

Five jobs in the slice publish salaries (annual USD): 60k, 70k, 80k, 95k, 120k.

- `p25 = 70k`, `median = 80k`, `p75 = 95k` (inclusive linear interpolation)
- `sample_size = 5` → `confidence = "low"` (< 10)

Percentiles — not averages — because salary data is noisy: one mistyped `$900,000`
posting would drag an average far up, while the median barely moves.

## Confidence

| sample_size (jobs with salary) | confidence |
| --- | --- |
| ≥ 30 | high |
| ≥ 10 | medium |
| < 10 | low |

These thresholds are deliberately lower than the matching service's (100/30): the sample
here is "jobs that *publish* a salary", a small fraction of any market slice (at the time
of writing, 43 of ~500 ingested jobs). With the matching thresholds everything would be
"low" forever and the field would carry no signal.

## No-data contract

If no job in the slice has usable salary data, `estimate()` returns **`None`** — never an
estimate full of zeros. A `$0` salary looks like data; `None` says "not enough data".
The consumer (the `/v1/analyze` endpoint, subphase 14.E) must render it as "insufficient
data", not as a number.

## Integration

14.E will call this right after 14.B/14.C, with the same slice:

```python
market_slice = await MarketService(session).get_market_slice(role="Backend Engineer")
match = compute_match(profile, market_slice)  # 14.C
salary = await SalaryService(session).estimate(market_slice)  # 14.D (this package)
```

Heads-up for 14.E: the current API schema (`app/api/schemas/response.py`) declares
`AnalyzeResponse.salary` as required and its percentiles as `int`. To honor the no-data
contract the field must become optional, and this service's floats must be rounded.

Note the nightly `MarketSnapshot` (step 12) also computes p25/p50/p75 — but globally,
per day, as a historical photo. This package computes them for *your* slice: your role,
your filters, your 30-day window.
