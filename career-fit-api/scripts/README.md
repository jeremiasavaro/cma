# Scripts - Herramientas de línea de comandos

Scripts operativos que se corren a mano, fuera del servidor FastAPI.

## ingest.py - Ingestion manual de Freehire

**Qué hace:** ejecuta **un ciclo completo de ingestion** por demanda, sin esperar
al scheduler diario (3 AM UTC). Usa exactamente el mismo pipeline que el
scheduler — `run_ingestion_cycle()` de [`app/ingestion/`](../app/ingestion/README.md):

```
API de Freehire → Client → Normalizer → Upserter → (Snapshot) → commit
```

El script solo traduce las opciones de línea de comandos a filtros de búsqueda,
configura el logging de consola y muestra el resumen final. Toda la lógica
pesada vive en `app/ingestion/`.

### Uso básico

```bash
uv run python scripts/ingest.py [opciones]
```

### Opciones

| Opción | Qué hace | Default |
|--------|----------|---------|
| `--q TEXTO` | Búsqueda por texto libre (como el buscador del sitio) | — |
| `--skills A,B,C` | Filtra por habilidades, separadas por coma (lógica OR: trae empleos con cualquiera de ellas) | — |
| `--country XX` | Filtra por código de país; se puede repetir (`--country US --country AR`) o separar por comas (`--country US,AR`) | — |
| `--days N` | Solo empleos publicados en los últimos N días | 2 (igual que el scheduler) |
| `--max-jobs N` | Corta después de ingerir N empleos (evita consultas gigantes) | 500 |
| `--no-snapshot` | No crea/actualiza el snapshot de mercado del día al final | snapshot activado |
| `-v`, `--verbose` | Logging en nivel DEBUG (muestra paginación y detalles del upsert) | INFO |

### Ejemplos reales

```bash
# Los empleos de los últimos 2 días (lo mismo que hace el scheduler cada noche)
uv run python scripts/ingest.py

# Empleos de Python o FastAPI de la última semana, con logs detallados
uv run python scripts/ingest.py --skills python,fastapi --days 7 -v

# Búsqueda por texto, limitada a 100 empleos, sin snapshot
uv run python scripts/ingest.py --q "backend engineer" --max-jobs 100 --no-snapshot

# Empleos de Estados Unidos y Argentina de los últimos 3 días
uv run python scripts/ingest.py --country US,AR --days 3
```

### Correr contra la base dockerizada

El `DATABASE_URL` por defecto apunta al host `db` (el nombre del servicio dentro
de Docker). Si corrés el script **desde tu máquina** (fuera de Docker), primero
levantá la base y apuntá a `localhost`:

```bash
# 1. Levantar solo PostgreSQL
docker compose -f docker/docker-compose.yml up -d db

# 2. Apuntar a la base desde fuera de Docker
export DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/career_fit

# 3. Correr la ingestion
uv run python scripts/ingest.py --days 2 -v
```

### Qué pasa al final

- Al terminar se imprime el resumen de `IngestionStats`: empleos insertados,
  actualizados, salteados (con los motivos), empresas y habilidades creadas, y
  salarios registrados.
- Salvo que pases `--no-snapshot`, también se crea o actualiza el
  `MarketSnapshot` del día (las agregaciones de mercado: top habilidades,
  ubicaciones, percentiles salariales).
- Todo el ciclo se confirma (commit) como una sola unidad: si algo falla, se
  deshace completo (rollback) y el script termina con código de salida 1.
  Si todo sale bien, el código de salida es 0.

### Relación con `app/ingestion/`

Este script es solo la "cáscara" de línea de comandos. Los detalles del pipeline
(reintentos HTTP, normalización defensiva, upsert idempotente, savepoints,
snapshots) están documentados en el
[README de ingestion](../app/ingestion/README.md).

## extract_profile.py - Prueba manual de extracción de perfil desde un CV

**Qué hace:** lee tu CV (un `.pdf` o un `.txt`), le manda el texto al modelo de
lenguaje (Groq) y te muestra el **perfil estructurado** que sale: seniority,
skills, experiencia, educación, idiomas y roles. Es una prueba rápida ("smoke
test") para ver cómo anda el pipeline de extracción de
[`app/services/cv/`](../app/services/cv/README.md) con un CV real.

```
Archivo (.pdf/.txt) → texto → CVExtractor → LLM (Groq) → perfil → (normaliza skills) → pantalla
```

El script solo extrae el texto del archivo, arma las piezas y muestra el
resultado. La lógica real vive en `app/services/cv/` y `app/services/llm/`.

### Uso

```bash
uv run python scripts/extract_profile.py ARCHIVO [--json] [-v]
```

| Opción | Qué hace | Default |
|--------|----------|---------|
| `ARCHIVO` | Ruta al CV, `.pdf` o `.txt` (otras extensiones se rechazan) | — |
| `--json` | Imprime el perfil completo como JSON (en vez del resumen) | resumen legible |
| `-v`, `--verbose` | Logging en nivel DEBUG | INFO |

### Ejemplos

```bash
# Resumen legible de tu CV en PDF
uv run python scripts/extract_profile.py cv/cv.pdf

# Perfil completo en JSON, guardado en un archivo (los logs van a stderr, no ensucian el JSON)
uv run python scripts/extract_profile.py cv/cv.pdf --json > profile.json

# Con un CV en texto plano y logs detallados
uv run python scripts/extract_profile.py cv/cv.txt -v
```

El **resumen** muestra: seniority, cantidad de skills / experiencias / estudios /
idiomas, los nombres de las skills, los roles y el uso de tokens (prompt,
completion y total). **No** imprime el texto del CV.

### Qué necesita

- **Un `.env` con `LLM_API_KEY`** (clave gratuita en
  [console.groq.com](https://console.groq.com)). Sin clave, el script termina
  con un mensaje que te lo explica.
- **Un modelo válido** en `LLM_MODEL` (por defecto `openai/gpt-oss-120b`). Si
  Groq da de baja un modelo, hay que cambiarlo en el `.env`.
- **La base de datos levantada es opcional.** Con la base, las skills se
  normalizan contra la taxonomía de la tabla `skills` (por ejemplo "py" →
  "Python"). Sin base, el script avisa con un warning y sigue: las skills
  quedan limpias y sin duplicados, pero **sin** compararse con la taxonomía.
  Si corrés fuera de Docker, apuntá `DATABASE_URL` a `localhost` (ver la
  sección de `ingest.py` más arriba).
- Solo se lee el texto del PDF: un PDF que es una foto escaneada (sin texto
  seleccionable) se rechaza con un mensaje claro.

### Errores comunes

| Mensaje | Qué hacer |
|---------|-----------|
| `LLM_API_KEY is not set` | Agregar la clave al `.env` |
| La respuesta del modelo "se cortó" | Subir `LLM_MAX_TOKENS` en el `.env` (por ejemplo 12000) |
| Rate limit con tiempo de espera | Esperar los segundos indicados y reintentar |

El código de salida es 0 si todo salió bien y 1 si algo falló (los errores van a
stderr).

### Privacidad

**El texto de tu CV viaja a Groq** (servidor de un tercero) para poder
extraerlo. No uses este script con CVs de otras personas sin su permiso. El
script y el extractor solo registran longitudes y cantidades en los logs, nunca
el contenido del CV.
