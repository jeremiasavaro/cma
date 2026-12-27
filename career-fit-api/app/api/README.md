# API - Endpoints and Schemas

## Current endpoints

### 1. GET /v1/health

**Purpose:** Verify that the API and the DB are working.

**Request:** None (GET with no body).

**Response (200):**
```json
{
  "status": "healthy",
  "database": "connected"
}
```

**What it checks:**
- The API is running
- The PostgreSQL connection works (runs `SELECT 1`)

**Usage:** Health checks (Kubernetes, uptime monitoring, etc.)

**File:** `app/api/routes/health.py`

### 2. POST /v1/analyze (NOT IMPLEMENTED)

**Purpose:** Analyze a CV against a target role using market data.

**Request body:**
```json
{
  "cv": "Full CV text (min 100 chars)...",
  "target": {
    "role": "Senior Backend Engineer",
    "location": "Buenos Aires, Argentina",
    "work_mode": "remote",
    "seniority": "senior",
    "skills": ["Python", "PostgreSQL", "AWS"]
  },
  "analysis": {
    "level": "full",
    "include_salary": true,
    "include_skill_gaps": true,
    "include_unlocked_opportunities": true,
    "include_career_paths": false,
    "include_salary_premiums": true
  }
}
```

**Response (200):**
```json
{
  "market_fit": {
    "current": 65.5,
    "potential": 82.3,
    "breakdown": {
      "skill_match": 70,
      "experience_match": 60,
      "location_fit": 65,
      "seniority_alignment": 68
    }
  },
  "skill_gaps": [
    {
      "skill": "Kubernetes",
      "priority": 1,
      "market_demand": 450,
      "match_impact": 12.5,
      "learning_time_months": 2
    }
  ],
  "salary": {
    "current": {
      "p25": 40000,
      "p50": 50000,
      "p75": 65000
    },
    "target": {
      "p25": 65000,
      "p50": 80000,
      "p75": 100000
    }
  },
  "salary_premiums": [
    {
      "skill": "Kubernetes",
      "delta": 8000
    }
  ],
  "unlocked_opportunities": [
    {
      "company": "TechCorp",
      "role": "Principal Backend Engineer",
      "salary_range": "90000-120000",
      "fit_score": 78
    }
  ],
  "career_paths": [
    {
      "role": "Tech Lead",
      "sequence": ["Learn Kubernetes", "Mentor juniors"],
      "timeline_months": 12
    }
  ],
  "confidence": {
    "market_fit": "high",
    "salary_estimate": "medium",
    "skill_gaps": "high"
  }
}
```

**Response (501):** Not implemented yet.

**File:** `app/api/routes/analyze.py`

## Schemas (app/api/schemas/)

### request.py - Input validation

**Enums:**

```python
class WorkMode(str, Enum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"

class Seniority(str, Enum):
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    PRINCIPAL = "principal"

class AnalysisLevel(str, Enum):
    BASIC = "basic"        # Fast, basic score
    STANDARD = "standard"  # Balance
    FULL = "full"          # Detallado, con recomendaciones
```

**Models:**

#### TargetRole
```python
class TargetRole(BaseModel):
    role: str  # "Senior Backend Engineer"
    location: str | None = None  # "Buenos Aires, Argentina"
    work_mode: WorkMode | None = None
    seniority: Seniority | None = None
    skills: list[str] = []  # Skills we look for in the role
```

#### AnalysisConfig
```python
class AnalysisConfig(BaseModel):
    level: AnalysisLevel = AnalysisLevel.FULL
    include_salary: bool = True
    include_skill_gaps: bool = True
    include_unlocked_opportunities: bool = True
    include_career_paths: bool = False
    include_salary_premiums: bool = True
```

#### AnalyzeRequest
```python
class AnalyzeRequest(BaseModel):
    cv: str  # min 100 characters
    target: TargetRole
    analysis: AnalysisConfig = AnalysisConfig()  # Default si no se proporciona
```

### response.py - Output schemas

**Models:**

#### MarketFit
```python
class MarketFit(BaseModel):
    current: float  # 0-100, how well it fits today
    potential: float  # 0-100, if critical skills are learned
    breakdown: dict[str, float]  # Componentes: skill_match, experience_match, ...
```

#### SkillGap
```python
class SkillGap(BaseModel):
    skill: str
    priority: int  # 1=critical, 5=low
    market_demand: int  # How many jobs require this skill
    match_impact: float  # How much the fit would improve (0-100)
    learning_time_months: int
```

#### SalaryEstimate
```python
class SalaryEstimate(BaseModel):
    p25: int  # Percentil 25 (anual, USD)
    p50: int  # Mediana
    p75: int  # Percentil 75
```

#### SalaryPremium
```python
class SalaryPremium(BaseModel):
    skill: str
    delta: int  # Salary delta (USD) if the skill is owned
```

#### UnlockedOpportunity
```python
class UnlockedOpportunity(BaseModel):
    company: str
    role: str
    salary_range: str  # "90000-120000"
    fit_score: float  # 0-100
```

#### CareerPath
```python
class CareerPath(BaseModel):
    role: str
    sequence: list[str]  # Pasos ("Learn Kubernetes", "Mentor juniors")
    timeline_months: int
```

#### AnalyzeResponse
```python
class AnalyzeResponse(BaseModel):
    market_fit: MarketFit
    skill_gaps: list[SkillGap]
    salary: dict[str, SalaryEstimate]  # {"current": {...}, "target": {...}}
    salary_premiums: list[SalaryPremium]
    unlocked_opportunities: list[UnlockedOpportunity]
    career_paths: list[CareerPath]
    confidence: dict[str, str]  # {"market_fit": "high", ...}
```

## How to add a new endpoint

1. **Create a file in `app/api/routes/`:**
   ```python
   from fastapi import APIRouter
   
   router = APIRouter(tags=["your_feature"])
   
   @router.get("/your-endpoint")
   async def your_endpoint(...):
       """Clear description."""
       pass
   ```

2. **Define schemas if needed:**
   - Inputs in `app/api/schemas/request.py`
   - Outputs in `app/api/schemas/response.py`

3. **Register it in `app/main.py`:**
   ```python
   from app.api.routes import your_feature
   
   app.include_router(your_feature.router, prefix=settings.API_PREFIX)
   ```

4. **Use FastAPI dependencies:**
   ```python
   @router.get("/jobs/{job_id}")
   async def get_job(
       job_id: int,
       session: AsyncSession = Depends(get_session)
   ):
       # session handles commit/rollback automatically
       repo = JobRepository(session)
       job = await repo.get_by_id(job_id)
       return job
   ```

## Automatic validation (Pydantic)

FastAPI + Pydantic validate types and ranges automatically.

```python
# Invalid request → 422 Unprocessable Entity
POST /v1/analyze
{
  "cv": "short",  # < 100 chars → ERROR
  "target": {
    "role": "Backend Engineer",
    "work_mode": "invalid"  # No en WorkMode enum → ERROR
  }
}
```

## Error handling

Global exception handler in `app/main.py`:

```python
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal server error",
            "message": str(exc) if settings.DEBUG else "An unexpected error occurred"
        }
    )
```

**In production (DEBUG=False):** Internal errors are hidden, only a generic message is returned.

**In development (DEBUG=True):** The full traceback is returned.

## CORS

Configured in `app/main.py`:

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # ⚠️ Restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

**In production:** Change it to:
```python
allow_origins=[
    "https://yourdomain.com",
    "https://app.yourdomain.com",
]
```

## Automatic documentation

FastAPI generates docs automatically:
- Swagger UI: `/docs` (if `DEBUG=True`)
- ReDoc: `/redoc` (if `DEBUG=True`)

In production (`DEBUG=False`), these are disabled for security.

## Endpoint testing

```bash
# Health check
curl http://localhost:8000/v1/health

# Analysis (still 501)
curl -X POST http://localhost:8000/v1/analyze \
  -H "Content-Type: application/json" \
  -d '{"cv": "Long CV text...", "target": {"role": "..."}}'
```

## Next steps documented

See:
- `app/services/README.md` — Services that run the logic (still stubs)
- `app/models/README.md` — DB schemas behind these Pydantic models
