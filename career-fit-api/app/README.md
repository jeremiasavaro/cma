# Career Fit Intelligence API - General Map

## What is this application?

It is an API that analyzes a person's professional profile (CV) against the current job market to determine:
- How well they fit a target role
- Which skills they are missing
- What their expected salary would be
- What new opportunities would open up if they learn certain skills

The application fetches real job data from Freehire, normalizes it, and stores it in PostgreSQL.

## Folder structure

```
app/
├── config.py              # Central configuration (DB URL, API keys, etc.)
├── database.py            # PostgreSQL connection and sessions
├── main.py                # FastAPI application factory
│
├── models/                # Database tables (15 total)
│   ├── job.py            # Jobs from the Freehire API
│   ├── company.py        # Companies
│   ├── skill.py          # Normalized skills
│   ├── role.py           # Normalized roles/positions
│   ├── salary_observation.py  # Salary observations
│   ├── market_snapshot.py     # Daily market aggregations
│   ├── profile.py        # User profiles
│   ├── analysis.py       # User analyses
│   ├── job_skill.py      # Relation: job ↔ skill
│   ├── job_role.py       # Relation: job ↔ role
│   └── ...
│
├── repositories/          # Data-access layer
│   ├── base.py           # BaseRepository (generic CRUD)
│   ├── job_repo.py       # Repository for jobs
│   ├── skill_repo.py     # Repository for skills
│   ├── company_repo.py   # Repository for companies
│   └── ...
│
├── api/                   # HTTP endpoints
│   ├── routes/
│   │   ├── health.py     # GET /v1/health (basic check)
│   │   └── analyze.py    # POST /v1/analyze (CV analysis)
│   └── schemas/
│       ├── request.py    # Input schemas (Pydantic validation)
│       └── response.py   # Output schemas
│
├── services/              # Business logic (partially implemented)
│   ├── llm/
│   │   ├── client.py     # LLM client (Groq/OpenAI)
│   │   ├── prompts.py    # Prompt templates
│   │   └── schemas.py    # Internal LLM schemas
│   └── cv/
│       ├── extractor.py  # Extracts structure from the CV (stub)
│       ├── normalizer.py # Normalizes skills
│       └── schemas.py    # CV schemas
│
└── ingestion/             # Freehire data-loading pipeline
    └── freehire/
        ├── client.py     # Cliente HTTP a API de Freehire
        ├── normalizer.py # Convierte registros brutos a nuestros modelos
        ├── upserter.py   # Inserta/actualiza en BD (idempotente)
        ├── scheduler.py  # Ejecutor diario
        └── snapshots/
            └── manager.py # Agregaciones diarias de mercado
```

## How the application starts

1. **Entry point:** `app/main.py` defines `create_app()`, which is a FastAPI factory function
2. **Lifespan (startup/shutdown):**
   - On startup: `init_db()` creates all tables in PostgreSQL
   - On shutdown: `close_db()` releases the connection
3. **Routes (routers):**
   - `/v1/health` → `app/api/routes/health.py` (health check)
   - `/v1/analyze` → `app/api/routes/analyze.py` (main analysis, not implemented yet)
4. **Middleware:** CORS enabled for all origins (needs to be restricted in production)

## Transaction convention (Step 11)

**Critical rule:** Transactions are ATOMIC at the session level.

```
User/Scheduler
    ↓
FastAPI request (creates the session)
    ↓
Repositories (flush only, never commit)
    ↓
Services (flush only, never commit)
    ↓
Session owner: commit on success, rollback on error
```

**Why:**
- One session = one transaction = one atomic change in the DB
- Repositories call `flush()` to send changes without committing
- The commit happens in ONE SINGLE PLACE: the session that creates it
- If anything fails, everything is undone (automatic rollback)

See `app/database.py::get_session()` for the implementation.

## Role of config.py

Centralizes ALL configuration:
- Database (DATABASE_URL, pool size)
- Freehire API (BASE_URL, timeouts)
- LLM (provider, API key, model)
- Analysis (depth, limits)
- Logging

Uses Pydantic Settings: reads `.env`, validates types, uses defaults.

```python
from app.config import get_settings
settings = get_settings()  # Instancia singleton
print(settings.DATABASE_URL)
```

## Role of database.py

Manages the PostgreSQL connection:
- `get_engine()` → singleton AsyncEngine (connection pool)
- `get_session_factory()` → singleton async_sessionmaker
- `get_session()` → FastAPI dependency (creates session + closes it automatically)
- `init_db()` → creates tables (called on startup)
- `close_db()` → releases connections (called on shutdown)

SQLAlchemy 2.0 async (`asyncpg`).

## Next steps documented

See:
- `app/ingestion/README.md` — Full data ingestion flow
- `app/models/README.md` — What each table stores
- `app/repositories/README.md` — Data access layer
- `app/api/README.md` — Endpoints and schemas
- `app/services/README.md` — Services (LLM, CV extraction)
