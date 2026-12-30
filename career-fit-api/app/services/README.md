# Services - Business Logic (Partially Implemented)

## Overview

Services implement the complex business logic. They depend on repositories for data access.

```
API Endpoint
    ↓
Service (business logic)
    ↓
Repository (acceso a datos)
    ↓
Base de datos
```

Current status:

| Service | Status | Documentation |
|----------|--------|---------------|
| `llm/` — LLM client (Groq), retries, response parsing, errors, prompts | Implemented | [llm/README.md](llm/README.md) |
| `cv/` — profile extraction from a CV and skill normalization | Implemented | [cv/README.md](cv/README.md) |
| `matching/` — fit score (`current`/`potential`) and skill gap list, pure and I/O-free | Implemented | [matching/README.md](matching/README.md) |
| `salary/` — percentile pay estimate (p25/median/p75) for a market slice | Implemented | [salary/README.md](salary/README.md) |
| `recommendations/` | Pending | see below |
| `market/` — market slice: recent postings and skill demand for a role | Implemented | [market/README.md](market/README.md) |

Flow already available: **CV (text) → prompt → Groq → validated JSON → `UserProfile`**.
Saving that profile to the database is not done yet (subphase 14.E).

## Missing Services (NOT IMPLEMENTED)

When `/v1/analyze` is implemented, these services will also be needed:

### MatchingScorer (covered by `matching/`, see [matching/README.md](matching/README.md))
Computes how well a profile fits a target role.
- Input: Profile, target Job(s)
- Output: Market fit score (0-100)
- Logic: Skill match + experience alignment + seniority + location

### SkillGapAnalyzer (covered by `matching/`, see [matching/README.md](matching/README.md))
Identifies which skills are missing and prioritizes by demand × impact × salary.
- Input: Profile, target role
- Output: list[SkillGap]

### SalaryEstimator (covered by `salary/`, see [salary/README.md](salary/README.md))
Estimates salary from the market slice's observed salaries.
- Input: MarketSlice (14.B)
- Output: SalaryEstimate (p25, median, p75, confidence) or None without data
- Data: SalaryObservation

### RecommendationEngine
Generates unlocked opportunities and career paths.
- Input: Profile, skill gaps, market data
- Output: UnlockedOpportunity[], CareerPath[]

## Dependency injection pattern

Services must receive repositories (not create them internally).

```python
# ✓ CORRECTO
class CVExtractor:
    def __init__(self, skill_repo: SkillRepository):
        self.skills = skill_repo
    
    async def normalize_skills(self, raw_skills):
        return [
            await self.skills.get_by_name(raw)
            for raw in raw_skills
        ]

# ❌ INCORRECTO - Crea repo internamente
class CVExtractor:
    async def normalize_skills(self, raw_skills):
        session = get_session()  # NO - tight coupling
        repo = SkillRepository(session)
        ...
```

## Endpoint integration

When `/v1/analyze` is implemented:

```python
@router.post("/analyze")
async def analyze_cv(
    request: AnalyzeRequest,
    session: AsyncSession = Depends(get_session),
    llm: LLMClient = Depends(get_llm),  # get_llm: does not exist yet (14.E)
):
    # Instantiate services with dependency injection.
    # `llm` is a shared LLMClient (lifespan singleton, subphase 14.E): it is not created
    # or closed per request.
    extractor = CVExtractor(llm, SkillRepository(session))
    scorer = MatchingScorer(JobRepository(session), SkillRepository(session))
    
    # 1. Extract profile from CV
    profile = await extractor.extract(request.cv)
    
    # 2. Query market data for target role
    jobs = await job_repo.get_by_title(request.target.role)
    
    # 3. Calculate fit
    market_fit = await scorer.score(profile, jobs)
    
    # 4. Identify gaps, salary, opportunities (services still missing)
    
    # 5. Return analysis (session auto-commit at this level)
    return AnalyzeResponse(...)
```

## LLM configuration (from app/config.py)

```python
LLM_PROVIDER: str = "groq"  # Provider to use
LLM_API_KEY: str = ""  # API key
LLM_BASE_URL: str = "https://api.groq.com/openai/v1"
LLM_MODEL: str = "openai/gpt-oss-120b"
LLM_TEMPERATURE: float = 0.1  # Deterministic (low)
LLM_MAX_TOKENS: int = 8000  # Headroom for reasoning models
LLM_TIMEOUT: float = 60.0  # Seconds per attempt
LLM_TOTAL_TIMEOUT: float = 120.0  # Seconds for the whole call (including retries)
```

To enable it, put your API key in `.env`:
```
LLM_API_KEY=your_groq_key_here
```

## Next steps

1. Persist the extracted profile (subphase 14.E)
2. Create the missing services (MatchingScorer, etc.)
3. Implement the `/v1/analyze` endpoint

See:
- `app/README.md` — Overall architecture
- `app/api/README.md` — Endpoint that will consume these services
- `app/repositories/README.md` — How to access data
