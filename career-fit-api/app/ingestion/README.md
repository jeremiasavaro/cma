# Ingestion - Freehire data pipeline

## Overall flow

```
API de Freehire
    ↓
Client (HTTP con reintentos)
    ↓
Normalizer (convierte datos brutos)
    ↓
Upserter (guarda en BD, idempotente)
    ↓
Market Snapshots (agregaciones diarias)
```

## Components

### 1. freehire/client.py - HTTP client for Freehire

**What it does:** Fetches jobs from the Freehire API with pagination and error handling.

**Features:**
- Async client (`httpx.AsyncClient`)
- **Smart retries:**
  - Transient errors: 429 (rate limit), 503 (service unavailable), network errors
  - Exponential backoff: 1-30 seconds between attempts (tenacity)
  - Maximum 5 attempts before failing
  
- **Security:**
  - Rejects invalid JSON numbers (Infinity, -Infinity, NaN) — prevents attacks
  - 10 MB limit per response (prevents OOM if upstream is compromised)
  - Validates the expected structure: `{"data": [...], "meta": {...}}`

- **Pagination:**
  - API caps queries at 10k records (offset + limit ≤ 10,000)
  - Total dataset: ~2M+ jobs, impossible to download everything
  - Strategy: narrow queries with filters (e.g. `posted_within_days=2`)

- **Available filters:**
  - `q`: text search
  - `skills`: filter by skills (comma-separated OR logic)
  - `countries`, `regions`, `cities`: location
  - `salary_min`, `salary_max`: salary range
  - `experience_years_min`, `experience_years_max`: years of experience
  - `posted_within_days`: jobs posted within the last N days (incremental window)
  - `visa_sponsorship`: whether it sponsors a visa
  - `requires_clearance`: whether it requires clearance
  - `sort`: `created_at`, `posted_at`, `view_count`, `salary_min`, `salary_max`
  - `order`: `asc` or `desc`

**Entry point:** `search_jobs()` (one page) or `iter_jobs()` (automatic iteration with pagination).

### 2. freehire/normalizer.py - Raw data normalization

**What it does:** Converts each raw API record into our models (Job, Company, Skill, SalaryObservation).

**Principles:**
- **Never raises exceptions:** If something is wrong, it returns `(None, skip_reason)` 
- **Tolerant of bad data:** Null fields, unexpected types, absurd values
- **Defensive:** sanitization, length limits, range validation

**Critical normalization decisions:**

| Decision | Implementation | Why |
|----------|-----------------|--------|
| **Job identity** | `external_id` (unique in Freehire) | Allows detecting duplicates and updates |
| **Company identity** | `external_id = company_slug` fallback: slug of the name | Normalizes different names for the same company |
| **Annualized salaries** | Multiplies by period (hourly×2080, monthly×12, etc.) | Comparability across different periods |
| **No currency conversion** | Stores original currency + value | Multinational data; conversion is analysis, not ingestion |
| **Skill cap** | Maximum 50 skills per job | Prevents unbounded Skill/JobSkill tables |
| **Salary validation** | 0 < annual < $100M | Rejects absurd or negative salaries |
| **Sanitization** | Removes NUL characters, replaces NaN/Inf with None | External input = untrusted |
| **Column limits** | Strings truncated per schema (e.g. title ≤500 characters) | Prevents database errors |

**Main functions:**
- `normalize_job(raw_dict)` → `(NormalizedRecord, skip_reason)` or `(None, skip_reason)`
- `NormalizedRecord` = container with: job, company, skills, salary

**Common skip reasons:**
- `not_a_dict`: payload is not a dictionary
- `missing_identity`: has neither external_id nor slug
- `missing_title`: empty or missing title
- `missing_company`: no company (some queries allow it, others don't)

### 3. freehire/upserter.py - Idempotent upsert

**What it does:** Inserts or updates records in the DB guaranteeing idempotency (running twice = same result as running once).

**Order of operations per record:**
1. Inserts or looks up Company (per-run cache)
2. Inserts or looks up Job (by `external_id`)
3. For each skill: inserts or looks up Skill (per-run cache)
4. Links Job ↔ Skill via JobSkill
5. Inserts SalaryObservation (one per job, source="posted")

**Idempotency:**
- Job.external_id: unique, UPDATE if it exists
- Company.external_id (slug): unique, reused if it exists
- Skill.name: unique, reused if it exists
- JobSkill: (job_id, skill_id) unique = additive, no duplicates

**Savepoints per record:**
```python
async with session.begin_nested():  # Nested transaction (savepoint)
    # Upsert the record
```
If a record fails, only that one is rolled back; the batch continues. Avoids "one bad record = the whole batch is lost".

**Stats:**
- `jobs_inserted`, `jobs_updated`, `jobs_skipped`
- `companies_created`, `skills_created`, `salaries_upserted`
- `skip_reasons`: dict with rejection reasons

### 4. freehire/scheduler.py - Daily runner

**What it does:** Runs the ingestion automatically every day at a fixed UTC hour.

**Configuration:**
- `INGESTION_DAILY_HOUR` (default: 3 = 3 AM UTC)
- Cycle: wait → run → logging → start over

**Entry points:**
- `run_ingestion_cycle()` → runs once (manual or for tests)
- `run_scheduler()` → infinite loop (production)

**Error handling:**
- Exceptions in the cycle are logged but swallowed
- The loop continues, retries the next day
- Resilient to transient Freehire or DB outages

### 5. snapshots/manager.py - Market aggregations

**What it does:** Creates a daily `MarketSnapshot` with aggregated statistics.

**Aggregations:**
- Total jobs, total companies
- Top 50 jobs by skill (most demanded)
- Top 50 jobs by location (with the most opportunities)
- Distribution by work mode (remote/hybrid/onsite)
- Salary percentiles (p25, p50, p75) by skill
- Salary percentiles by location

**Recency window:**

Each snapshot is a "photo" of the market on its date. To keep the photo
clean, **it only counts the jobs the ingestion saw recently**: a sliding
30-day window (`DEFAULT_RECENCY_DAYS`) backwards from the snapshot
date, based on the `Job.last_seen_at` column.

- **What `last_seen_at` is:** the last time the ingestion saw that job in
  the Freehire API. The upserter refreshes it on EVERY sighting (both when
  inserting and when updating).
- **Why the window exists:** without it, each snapshot would count ALL the
  jobs ever stored, including dead postings that no longer exist
  in the API. The numbers would grow forever and the photo would be dirty.
- **How it works:** a job counts only if
  `last_seen_at >= (snapshot date - 30 days)`. The `recency_days`
  parameter of `create_snapshot()` allows changing the window.
- **Old snapshots are not touched:** the window applies at the moment of creating
  (or recreating) a snapshot; historical rows stay as they were.

**Idempotency:** One snapshot per day. Re-running on the same day = updates instead of duplicating.

## Manual cycle (for testing/debugging)

```python
from app.database import get_session_factory
from app.ingestion.freehire.scheduler import run_ingestion_cycle

async def test():
    factory = get_session_factory()
    async with factory() as session:
        await run_ingestion_cycle(session)
        await session.commit()  # Manual commit here
```

## Ingestion decisions grounded in the code

All the decisions above are codified:

| File | Line | Decision |
|---------|-------|----------|
| `normalizer.py:40` | `_PERIOD_TO_ANNUAL` | Period-to-annual multipliers |
| `normalizer.py:34` | `_MAX_SKILLS_PER_JOB = 50` | Skill cap |
| `normalizer.py:37` | `_MAX_ANNUAL_SALARY` | Salary limit ($100M) |
| `client.py:40` | `MAX_RESPONSE_BYTES` | 10 MB limit |
| `client.py:40` | `MAX_PAGINATION_DEPTH` | 10k record cap |
| `client.py:131-136` | `@retry(...)` | Retries with exponential backoff |
| `upserter.py` (inline with savepoints) | `async with session.begin_nested():` | Savepoint per record |
| `scheduler.py:59` | `INGESTION_DAILY_HOUR` | Fixed UTC hour |

## End-to-end flow: one full cycle

1. **Scheduler fires** `run_ingestion_cycle()` at 3 AM UTC
2. **Client iterates jobs** via `iter_jobs(posted_within_days=2)` (last 48 hours)
3. **Normalizer processes each** raw dictionary → `(NormalizedRecord, skip_reason)`
4. **Upserter persists** with savepoints: Company → Job → Skills → Salary
   (and refreshes `last_seen_at` for each job seen)
5. **Stats accumulate** jobs_inserted, jobs_updated, jobs_skipped, skip_reasons
6. **SnapshotManager creates/updates** the day's MarketSnapshot, counting only
   jobs seen in the last 30 days (recency window)
7. **Session.commit()** confirms EVERYTHING (or rollback if something failed)
8. **Logs** summary: "Inserted 1234, Updated 567, Skipped 89 (reasons: ...)"
9. **Loop sleeps** until tomorrow at 3 AM

So:
- The DB has fresh jobs (at most 48 hours old)
- User analysis (the /analyze endpoint) queries current data
- Historical snapshots enable temporal analysis (trends)
