# Models - The 15 database tables

## Overview

The database is split into 3 domains:

1. **Job market** (Freehire): jobs, companies, skills, roles, salaries, snapshots
2. **User profiles**: profiles, profile skills, profile experience
3. **Analysis**: analyses, analysis skill gaps, analysis salaries, analysis recommendations

## The 15 tables

### Domain 1: Job Market (9 tables)

#### 1. **jobs** (app/models/job.py)
**What it stores:** Individual jobs from the Freehire API.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK, autoincrement |
| external_id | string(100) | Unique Freehire ID, source of idempotency |
| title | string(500) | Job title |
| description | text | Full description |
| location | string(200) | "Remote", "Buenos Aires, Argentina", etc. |
| work_mode | string(20) | "remote", "hybrid", "onsite" |
| company_id | int FK | → companies.id |
| posted_at | datetime | When it was published |
| source_url | string(1000) | URL to the original posting |
| raw_data | JSONB | Full API response (for reprocessing) |
| created_at | datetime | When it was inserted into our DB |
| updated_at | datetime | Last update |

**Indexes:** `(title, location)`, `(company_id, posted_at)`, `(work_mode, posted_at)`

**Relationships:**
- `company: Company` (many jobs → 1 company)
- `skills: list[JobSkill]` (many-to-many via JobSkill)
- `roles: list[JobRole]` (many-to-many via JobRole)
- `salary_observations: list[SalaryObservation]` (1 job → many salaries)

#### 2. **companies** (app/models/company.py)
**What it stores:** Companies that post jobs.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK, autoincrement |
| external_id | string(300) | Freehire company_slug (unique) |
| name | string(300) | Company name |
| description | text | Company description |
| website | string(500) | Website URL |
| headquarters | string(200) | Main location |
| industry | string(100) | Industry (Tech, Finance, etc.) |
| company_size | string(50) | "1-10", "11-50", "50-250", etc. |
| raw_data | JSONB | Additional Freehire data |
| created_at | datetime | |
| updated_at | datetime | |

**Indexes:** external_id (unique)

**Relationships:**
- `jobs: list[Job]` (1 company → many jobs)

#### 3. **skills** (app/models/skill.py)
**What it stores:** Normalized skills (unique skills dictionary).

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK, autoincrement |
| name | string(200) | Canonical name ("Python", "React", "AWS") |
| category | string(50) | "programming", "framework", "cloud", "database", "tool", "soft" |
| aliases | JSONB array | Variants ["py", "python3.11", ...] |
| description | text | What this skill is |
| is_active | boolean | Whether it is currently used in the market |
| raw_data | JSONB | Additional metadata |
| created_at | datetime | |
| updated_at | datetime | |

**Indexes:** `name` (unique), `(category, is_active)`

**Relationships:**
- `job_skills: list[JobSkill]` (many-to-many)
- `profile_skills: list[ProfileSkill]` (many-to-many)

**Purpose:** Guarantee that "Python", "py", "python3" map to the same canonical skill. Makes it easier to compare market demand against user skills.

#### 4. **roles** (app/models/role.py)
**What it stores:** Normalized roles/positions.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK, autoincrement |
| name | string(200) | Canonical name ("Backend Engineer", "Data Scientist") |
| category | string(100) | "engineering", "data", "product", "sales", etc. |
| level | string(50) | "junior", "mid", "senior", "lead", "principal" |
| aliases | JSONB array | Variants ["Back-end Engineer", "Server-side Engineer"] |
| description | text | |
| is_active | boolean | |
| raw_data | JSONB | |
| created_at | datetime | |
| updated_at | datetime | |

**Indexes:** `name` (unique)

**Relationships:**
- `job_roles: list[JobRole]` (many-to-many)
- `profile_roles: list[ProfileRole]` (many-to-many)

#### 5. **job_skill** (app/models/job_skill.py)
**What it stores:** Relationship between jobs and required skills.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| job_id | int FK | → jobs.id |
| skill_id | int FK | → skills.id |
| confidence | float | 0.0-1.0, confidence that this skill is required |
| is_required | boolean | Mandatory skill vs. nice-to-have |
| source | string(100) | "posted" (from the posting), "llm" (extracted by AI) |

**Indexes:** `(job_id, skill_id)` (unique), `(skill_id, job_id)`

**Relationships:**
- `job: Job` (many)
- `skill: Skill` (many)

#### 6. **job_role** (app/models/job_role.py)
**What it stores:** Relationship between jobs and roles.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| job_id | int FK | → jobs.id |
| role_id | int FK | → roles.id |
| confidence | float | 0.0-1.0, how well this job maps to the role |
| source | string(100) | "posted", "llm" |

**Indexes:** `(job_id, role_id)` (unique)

#### 7. **salary_observation** (app/models/salary_observation.py)
**What it stores:** Salary data extracted from postings.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| job_id | int FK | → jobs.id |
| min_salary | decimal | Annual minimum (in USD if possible) |
| max_salary | decimal | Annual maximum |
| median_salary | decimal | Median (if provided) |
| currency | string(10) | "USD", "ARS", etc. (not converted) |
| period | string(20) | "yearly" (we store everything as annual) |
| source | string(100) | "posted" (from the posting), etc. |
| confidence | float | 0.0-1.0, confidence in the data |
| raw_data | JSONB | Original salary data |
| created_at | datetime | |
| updated_at | datetime | |

**Relationships:**
- `job: Job` (many → 1)

#### 8. **market_snapshot** (app/models/market_snapshot.py)
**What it stores:** Daily snapshot of the job market (aggregations).

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| date | date | Snapshot day (unique) |
| total_jobs | int | Total jobs in the market that day |
| total_companies | int | Number of active companies |
| jobs_by_skill | JSONB | Top 50 most in-demand skills |
| jobs_by_location | JSONB | Top 50 locations |
| jobs_by_work_mode | JSONB | Counts by remote/hybrid/onsite |
| salary_by_skill | JSONB | Percentiles (p25, p50, p75) per skill |
| salary_by_location | JSONB | Percentiles per location |
| created_at | datetime | |
| updated_at | datetime | |

**Purpose:** Historical analysis (market trends) without re-aggregating every time.

### Domain 2: User Profiles (5 tables)

#### 9. **profiles** (app/models/profile.py)
**What it stores:** User profile.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| user_id | string | User ID (from external auth system) |
| email | string(300) | Email |
| full_name | string(300) | Full name |
| current_role | string(200) | Current position |
| current_company | string(300) | Current company |
| target_roles | JSONB array | Roles they aspire to |
| salary_expectations | JSONB | Expected salary range |
| raw_data | JSONB | CV or additional data |
| created_at | datetime | |
| updated_at | datetime | |

**Indexes:** user_id (unique)

**Relationships:**
- `skills: list[ProfileSkill]` (many-to-many)
- `experience: list[ProfileExperience]` (1 → many)
- `analyses: list[Analysis]` (1 → many)

#### 10. **profile_skill** (app/models/profile_skill.py)
**What it stores:** User skills with proficiency.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| profile_id | int FK | → profiles.id |
| skill_id | int FK | → skills.id |
| proficiency | int | 1-5 (scale) |
| years_experience | float | Years using this skill |
| is_primary | boolean | Primary skill vs. secondary |
| source | string(100) | "cv" (extracted from CV), "form" (entered manually) |
| created_at | datetime | |

**Indexes:** `(profile_id, skill_id)` (unique)

#### 11. **profile_experience** (app/models/profile_experience.py)
**What it stores:** User work experience.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| profile_id | int FK | → profiles.id |
| company | string(300) | Company name |
| role | string(200) | Job title |
| role_id | int FK | → roles.id (normalized role, nullable) |
| start_date | date | |
| end_date | date | |
| description | text | Description of responsibilities |
| skills_used | JSONB array | Skills used |
| created_at | datetime | |

**Purpose:** Map experience to normalized roles. Used for matching.

### Domain 3: Analysis (2 tables + 3 details)

#### 12. **analyses** (app/models/analysis.py)
**What it stores:** Result of a user vs. target role analysis.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| profile_id | int FK | → profiles.id |
| target_role | string(200) | Target role (e.g. "Senior Backend Engineer") |
| target_location | string(200) | Target location |
| market_fit_score | float | 0-100, how good the fit is |
| analysis_level | string(50) | "basic", "standard", "full" |
| raw_response | JSONB | Full response |
| created_at | datetime | |

**Relationships:**
- `skill_gaps: list[AnalysisSkillGap]` (1 → many)
- `salaries: list[AnalysisSalary]` (1 → many)
- `recommendations: list[AnalysisRecommendation]` (1 → many)

#### 13. **analysis_skill_gap** (app/models/analysis_skill_gap.py)
**What it stores:** Skills the user is missing for the target role.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| analysis_id | int FK | → analyses.id |
| skill_name | string(200) | Skill name |
| priority_score | float | 1.0 = critical, 0.1 = optional |
| market_demand | int | How many jobs require this skill |
| match_impact | float | How much the fit would improve if they learn it |
| estimated_learning_time | int | Estimated months to master it |

#### 14. **analysis_salary** (app/models/analysis_salary.py)
**What it stores:** Salary estimates.

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| analysis_id | int FK | → analyses.id |
| scenario | string(100) | "current", "target", "stretched" |
| p25_salary | decimal | 25th percentile |
| p50_salary | decimal | Median |
| p75_salary | decimal | 75th percentile |
| method | string(100) | "percentile" (from the market), "model" (ML), "rule" |
| confidence | float | Confidence of the estimate |

#### 15. **analysis_recommendation** (app/models/analysis_recommendation.py)
**What it stores:** Action recommendations (learn skills, change roles, etc.).

| Field | Type | Notes |
|-------|------|-------|
| id | int | PK |
| analysis_id | int FK | → analyses.id |
| type | string(100) | "skill_to_learn", "role_transition", "location_move" |
| target_name | string(300) | What to learn/change |
| fit_score_delta | float | How much the fit would go up if they do it |
| priority | int | 1 (critical) to 5 (low) |
| estimated_time | int | Months to achieve it |

## Relationships visualized

```
Mercado Laboral
───────────────────
Job
  ├─ Company (N:1) — which company posts the job
  ├─ JobSkill (1:N) — which skills it requires
  │   └─ Skill (1:N)
  ├─ JobRole (1:N) — which roles it is classified as
  │   └─ Role (1:N)
  └─ SalaryObservation (1:N) — salary data

MarketSnapshot — daily aggregations of the above


User & Analysis
──────────────────
Profile
  ├─ ProfileSkill (1:N) — the user's skills
  │   └─ Skill (1:N)
  ├─ ProfileExperience (1:N) — work history
  │   └─ Role (1:N) [normalized role_id]
  └─ Analysis (1:N) — analyses performed
      ├─ AnalysisSkillGap (1:N)
      ├─ AnalysisSalary (1:N)
      └─ AnalysisRecommendation (1:N)
```

## Database conventions

1. **Timestamps:** Always `created_at` (never changes) + `updated_at` (gets updated)
2. **Soft deletes:** Not implemented; deletions are hard (CASCADE where needed)
3. **Lazy loading:** All relationships use `lazy="selectin"` (eager, N+1-safe)
4. **Cascade:** Jobs, Experiences, Skills deletes = cascade to their relationships
5. **Indexes:** Judiciously added for common queries (skill-by-name, job-by-external_id)
6. **JSONB:** For semi-structured data (raw_data, snapshot aggregations)
7. **Inheritance:** All tables inherit from `Base` (app/database.py::Base)

## Common queries

**Jobs with all their skills:**
```python
job = await session.get(Job, job_id)
# job.skills is already loaded (lazy="selectin")
for job_skill in job.skills:
    print(job_skill.skill.name, job_skill.confidence)
```

**Companies + their jobs:**
```python
company = await session.get(Company, company_id)
# company.jobs is already loaded
```

**Snapshot: market data by location:**
```python
snapshot = await manager.get_today_snapshot(session)
top_locations = snapshot.jobs_by_location[:10]
salaries_in_sf = snapshot.salary_by_location.get("San Francisco")
```

See `app/repositories/README.md` for low-level CRUD operations.
