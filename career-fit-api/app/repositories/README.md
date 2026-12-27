# Repositories - Data Access Layer

## What is a repository?

A repository is the layer that talks to the database. It is the ONLY place where SQL happens (via SQLAlchemy).

**Golden rule:** Services do NOT talk directly to SQLAlchemy. They use repositories.

```
API/Service
    ↓
Repository (conoce SQL, conoce el modelo)
    ↓
SQLAlchemy + PostgreSQL
```

**Benefit:** Switching databases (PostgreSQL → MySQL) only requires rewriting repositories, not the whole app.

## BaseRepository - Generic CRUD

File: `app/repositories/base.py`

**What it does:** Implements basic CRUD for any SQLAlchemy model.

```python
class BaseRepository(Generic[ModelType]):
    """Generic async CRUD for a SQLAlchemy model."""
    
    async def get_by_id(id: int) -> ModelType | None
    async def list(limit=50, offset=0) -> list[ModelType]
    async def create(**kwargs) -> ModelType
    async def update(instance, **kwargs) -> ModelType
    async def delete(instance) -> None
```

**Note on transactions:** All methods call `flush()`, NEVER `commit()`.

- `flush()` = sends pending SQL changes to PostgreSQL without confirming the transaction
- `commit()` = confirms. Happens EXACTLY ONCE, in the session owner

See `app/database.py::get_session()` where the commit happens.

### Base methods

#### `get_by_id(id: int)`
Fetches a record by PK.
```python
job = await job_repo.get_by_id(123)
# Devuelve Job o None
```

#### `list(limit: int = 50, offset: int = 0)`
Paginates records.
```python
jobs = await job_repo.list(limit=10, offset=0)  # Primeros 10
jobs = await job_repo.list(limit=10, offset=10)  # Siguientes 10
```

#### `create(**kwargs)`
Creates a new record.
```python
job = await job_repo.create(
    title="Backend Engineer",
    location="Buenos Aires",
    company_id=5
)
# Already has an ID (auto-refreshed)
```

#### `update(instance, **kwargs)`
Updates an already loaded record.
```python
job = await job_repo.get_by_id(123)
job = await job_repo.update(job, title="Senior Backend Engineer")
```

#### `delete(instance)`
Deletes a record.
```python
job = await job_repo.get_by_id(123)
await job_repo.delete(job)
```

## Concrete Repositories

### 1. JobRepository (app/repositories/job_repo.py)

Extends `BaseRepository[Job]`.

**Extra methods:**
- `get_by_external_id(external_id: str)` → `Job | None`
  - Looks up by the unique Freehire ID
  - Used in ingestion to detect duplicates (upsert)

### 2. SkillRepository (app/repositories/skill_repo.py)

Extends `BaseRepository[Skill]`.

**Extra methods:**
- `get_by_name(name: str)` → `Skill | None`
  - Looks up by canonical name (usually lowercase)
  - Used for normalization and ingestion

### 3. CompanyRepository (app/repositories/company_repo.py)

Extends `BaseRepository[Company]`.

**Extra methods:**
- `get_by_external_id(external_id: str)` → `Company | None`
  - Looks up by company slug
  - Used in ingestion to reuse companies

### 4. ProfileRepository (app/repositories/profile_repo.py)

Extends `BaseRepository[Profile]`.

**Extra methods:**
- `get_by_user_id(user_id: str)` → `Profile | None`
  - Looks up a specific user's profile
  - Each user has 0 or 1 profile

### 5. AnalysisRepository (app/repositories/analysis_repo.py)

Extends `BaseRepository[Analysis]`.

**Extra methods:**
- `get_by_profile_id(profile_id: int)` → `list[Analysis]`
  - Fetches all analyses for a user
  - Useful for history

### 6. RoleRepository (app/repositories/role_repo.py)

Extends `BaseRepository[Role]`.

**Extra methods:**
- `get_by_name(name: str)` → `Role | None`
  - Looks up by canonical role name
  - Normalization similar to skills

## Usage pattern in code

### In ingestion (freehire/upserter.py)

```python
class FreehireUpserter:
    def __init__(self, session: AsyncSession):
        self.jobs = JobRepository(session)
        self.companies = CompanyRepository(session)
        self.skills = SkillRepository(session)
    
    async def upsert_batch(self, raw_jobs):
        for raw in raw_jobs:
            # Buscar o crear empresa
            company = await self.companies.get_by_external_id(
                raw["company_slug"]
            )
            if not company:
                company = await self.companies.create(
                    external_id=raw["company_slug"],
                    name=raw["company_name"]
                )
            
            # Buscar o crear empleo (por external_id = upsert)
            job = await self.jobs.get_by_external_id(raw["id"])
            if job:
                job = await self.jobs.update(job, title=raw["title"], ...)
            else:
                job = await self.jobs.create(
                    external_id=raw["id"],
                    title=raw["title"],
                    company_id=company.id,
                    ...
                )
```

### In an endpoint (api/routes/analyze.py, once implemented)

```python
@router.post("/analyze")
async def analyze_cv(
    request: AnalyzeRequest,
    session: AsyncSession = Depends(get_session)
):
    # Session handles commit/rollback automatically
    profile_repo = ProfileRepository(session)
    
    # Look up the user's profile
    profile = await profile_repo.get_by_user_id(user_id)
    if not profile:
        # Crear uno nuevo
        profile = await profile_repo.create(
            user_id=user_id,
            full_name=request.cv_info.name,
            ...
        )
    
    # Analysis (not implemented yet)
    analysis = await analysis_repo.create(
        profile_id=profile.id,
        target_role=request.target.role,
        market_fit_score=calculate_fit(...)
    )
    
    # Here the session commits automatically (get_session)
    return analysis
```

## Composing repositories in services

Services depend on repositories, not on SQLAlchemy directly.

```python
class MatchingScorer:
    """Computes how well a profile fits a job."""
    
    def __init__(self, job_repo: JobRepository, skill_repo: SkillRepository):
        self.jobs = job_repo
        self.skills = skill_repo
    
    async def score(self, profile: Profile, target_role: str) -> float:
        # Search jobs matching the target role
        jobs = await self.jobs.get_by_title(target_role)  # (hypothetical)
        
        # Compute score based on skill matching
        score = 0.0
        for skill in profile.skills:
            # Buscar demanda en el mercado
            ...
        return score
```

## Transactions: The golden rule

**Step 11 (from the code):**

```
Repositorio:   flush()  → SQL push sin confirmar
Servicio:      flush()  → SQL push sin confirmar
Session owner: commit() → CONFIRMACIÓN REAL
              rollback() → DESHACER TODO
```

**Example:** If within one transaction:
1. `CompanyRepository.create()` → flush ✓
2. `JobRepository.create()` → flush ✓
3. `SkillRepository.create()` → ERROR

Then:
- The DB sees changes 1 and 2 sent (flushed) but NOT confirmed (not committed)
- SQLAlchemy rolls back automatically → the DB returns to its initial state
- The client gets an error, the DB is clean (no intermediate state)

**DO NOT do in a repository:**
```python
await session.commit()  # ❌ PROHIBITED
```

**DO:**
```python
await session.flush()   # ✓ OK
```

## Per-run caching in the upserter

The upserter is the only one that carries an exception: it does local caching to avoid re-querying the same thing N times per batch.

```python
class FreehireUpserter:
    def __init__(self, session):
        self._company_cache: dict[str, Company] = {}  # Cache local
        self._skill_cache: dict[str, Skill] = {}
    
    async def upsert_batch(self, raw_jobs):
        for raw in raw_jobs:
            company_slug = raw["company_slug"]
            # Antes: consultar BD
            if company_slug in self._company_cache:
                company = self._company_cache[company_slug]
            else:
                company = await self.companies.get_by_external_id(...)
                if company:
                    self._company_cache[company_slug] = company
                # ... crear si no existe
```

**Advantage:** In a batch of 500 jobs, it avoids 400+ redundant queries for the same company.

## Custom queries

Sometimes you need something more complex than base CRUD.

```python
class JobRepository(BaseRepository[Job]):
    async def get_by_title_and_location(
        self,
        title: str,
        location: str
    ) -> list[Job]:
        """Searches jobs by title and location."""
        result = await self.session.execute(
            select(Job).where(
                (Job.title.ilike(f"%{title}%")) &
                (Job.location.ilike(f"%{location}%"))
            )
        )
        return list(result.scalars().all())
```

**Note:** `ilike` = case-insensitive LIKE (PostgreSQL).

## Next steps

See:
- `app/database.py` — How sessions are created/closed
- `app/models/README.md` — What fields each table has
- `app/ingestion/README.md` — Real usage example (upserter)
