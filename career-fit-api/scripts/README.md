# Scripts - Command-line tools

Operational scripts run by hand, outside the FastAPI server.

## ingest.py - Manual Freehire ingestion

**What it does:** runs **one full ingestion cycle** on demand, without waiting
for the daily scheduler (3 AM UTC). It uses exactly the same pipeline as the
scheduler — `run_ingestion_cycle()` from [`app/ingestion/`](../app/ingestion/README.md):

```
API de Freehire → Client → Normalizer → Upserter → (Snapshot) → commit
```

The script only translates the command-line options into search filters,
sets up console logging and prints the final summary. All the heavy logic
lives in `app/ingestion/`.

### Basic usage

```bash
uv run python scripts/ingest.py [opciones]
```

### Options

| Option | What it does | Default |
|--------|----------|---------|
| `--q TEXTO` | Free-text search (like the site's search box) | — |
| `--skills A,B,C` | Filters by skills, comma-separated (OR logic: fetches jobs with any of them) | — |
| `--country XX` | Filters by country code; can be repeated (`--country US --country AR`) or comma-separated (`--country US,AR`) | — |
| `--days N` | Only jobs posted in the last N days | 2 (same as the scheduler) |
| `--max-jobs N` | Stops after ingesting N jobs (avoids huge queries) | 500 |
| `--no-snapshot` | Does not create/update the day's market snapshot at the end | snapshot enabled |
| `-v`, `--verbose` | DEBUG-level logging (shows pagination and upsert details) | INFO |

### Real examples

```bash
# Jobs from the last 2 days (same as the nightly scheduler run)
uv run python scripts/ingest.py

# Python or FastAPI jobs from the last week, with verbose logs
uv run python scripts/ingest.py --skills python,fastapi --days 7 -v

# Text search, capped at 100 jobs, no snapshot
uv run python scripts/ingest.py --q "backend engineer" --max-jobs 100 --no-snapshot

# Jobs from the United States and Argentina, last 3 days
uv run python scripts/ingest.py --country US,AR --days 3
```

### Running against the dockerized database

The default `DATABASE_URL` points to the `db` host (the service name inside
Docker). If you run the script **from your machine** (outside Docker), first
start the database and point to `localhost`:

```bash
# 1. Levantar solo PostgreSQL
docker compose -f docker/docker-compose.yml up -d db

# 2. Apuntar a la base desde fuera de Docker
export DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/career_fit

# 3. Correr la ingestion
uv run python scripts/ingest.py --days 2 -v
```

### What happens at the end

- When it finishes, the `IngestionStats` summary is printed: jobs inserted,
  updated, skipped (with the reasons), companies and skills created, and
  salaries recorded.
- Unless you pass `--no-snapshot`, the day's `MarketSnapshot` is also created
  or updated (the market aggregations: top skills, locations, salary
  percentiles).
- The whole cycle is committed as a single unit: if anything fails, it is
  rolled back completely and the script ends with exit code 1.
  If everything goes well, the exit code is 0.

### Relationship with `app/ingestion/`

This script is just the command-line "shell". The pipeline details
(HTTP retries, defensive normalization, idempotent upsert, savepoints,
snapshots) are documented in the
[ingestion README](../app/ingestion/README.md).

## extract_profile.py - Manual test of profile extraction from a CV

**What it does:** reads your CV (a `.pdf` or a `.txt`), sends the text to the
language model (Groq) and shows you the resulting **structured profile**: seniority,
skills, experience, education, languages and roles. It is a quick smoke
test to see how the extraction pipeline of
[`app/services/cv/`](../app/services/cv/README.md) behaves with a real CV.

```
Archivo (.pdf/.txt) → texto → CVExtractor → LLM (Groq) → perfil → (normaliza skills) → pantalla
```

The script only extracts the text from the file, wires up the pieces and shows the
result. The real logic lives in `app/services/cv/` and `app/services/llm/`.

### Usage

```bash
uv run python scripts/extract_profile.py ARCHIVO [--json] [-v]
```

| Option | What it does | Default |
|--------|----------|---------|
| `ARCHIVO` | Path to the CV, `.pdf` or `.txt` (other extensions are rejected) | — |
| `--json` | Prints the full profile as JSON (instead of the summary) | readable summary |
| `-v`, `--verbose` | DEBUG-level logging | INFO |

### Examples

```bash
# Resumen legible de tu CV en PDF
uv run python scripts/extract_profile.py cv/cv.pdf

# Perfil completo en JSON, guardado en un archivo (los logs van a stderr, no ensucian el JSON)
uv run python scripts/extract_profile.py cv/cv.pdf --json > profile.json

# Con un CV en texto plano y logs detallados
uv run python scripts/extract_profile.py cv/cv.txt -v
```

The **summary** shows: seniority, number of skills / experiences / studies /
languages, the skill names, the roles and the token usage (prompt,
completion and total). It does **not** print the CV text.

### What it needs

- **A `.env` with `LLM_API_KEY`** (free key at
  [console.groq.com](https://console.groq.com)). Without a key, the script exits
  with a message explaining it.
- **A valid model** in `LLM_MODEL` (default `openai/gpt-oss-120b`). If
  Groq retires a model, it must be changed in the `.env`.
- **A running database is optional.** With the database, skills are
  normalized against the taxonomy in the `skills` table (for example "py" →
  "Python"). Without a database, the script warns and continues: the skills
  come out clean and deduplicated, but **without** being matched against the taxonomy.
  If you run outside Docker, point `DATABASE_URL` to `localhost` (see the
  `ingest.py` section above).
- Only the PDF's text is read: a PDF that is a scanned photo (with no
  selectable text) is rejected with a clear message.

### Common errors

| Message | What to do |
|---------|-----------|
| `LLM_API_KEY is not set` | Add the key to the `.env` |
| The model's response "got cut off" | Raise `LLM_MAX_TOKENS` in the `.env` (for example 12000) |
| Rate limit with a wait time | Wait the indicated seconds and retry |

The exit code is 0 if everything went well and 1 if something failed (errors go to
stderr).

### Privacy

**Your CV's text travels to Groq** (a third-party server) in order to
extract it. Do not use this script with other people's CVs without their permission. The
script and the extractor only log lengths and counts, never
the CV's content.
