# Services - Lógica de Negocio (Parcialmente Implementada)

## Visión general

Los servicios implementan la lógica de negocio compleja. Dependen de repositorios para acceso a datos.

```
API Endpoint
    ↓
Service (lógica de negocio)
    ↓
Repository (acceso a datos)
    ↓
Base de datos
```

Estado actual:

| Servicio | Estado | Documentación |
|----------|--------|---------------|
| `llm/` — cliente de LLM (Groq), reintentos, lectura de respuestas, errores, prompts | Implementado | [llm/README.md](llm/README.md) |
| `cv/` — extracción de perfil desde un CV y normalización de skills | Implementado | [cv/README.md](cv/README.md) |
| `matching/` — puntaje de encaje (`current`/`potential`) y lista de skill gaps, puro y sin I/O | Implementado | [matching/README.md](matching/README.md) |
| `salary/`, `recommendations/` | Pendiente | ver abajo |
| `market/` — recorte de mercado: ofertas recientes y demanda de skills para un rol | Implementado | [market/README.md](market/README.md) |

Flujo ya disponible: **CV (texto) → prompt → Groq → JSON validado → `UserProfile`**.
Guardar ese perfil en la base de datos todavía no está hecho (subfase 14.E).

## Servicios Faltantes (NOT IMPLEMENTED)

Cuando se implemente `/v1/analyze`, estos servicios también serán necesarios:

### MatchingScorer (cubierto por `matching/`, ver [matching/README.md](matching/README.md))
Calcula qué tan bien se ajusta un perfil a un rol objetivo.
- Input: Profile, target Job(s)
- Output: Market fit score (0-100)
- Lógica: Skill match + experience alignment + seniority + location

### SkillGapAnalyzer (cubierto por `matching/`, ver [matching/README.md](matching/README.md))
Identifica qué skills faltan y prioriza por demanda × impacto × salario.
- Input: Profile, target role
- Output: list[SkillGap]

### SalaryEstimator
Estima salario usando percentiles de mercado o modelos ML.
- Input: Profile, target role, location
- Output: SalaryEstimate (p25, p50, p75)
- Datos: MarketSnapshot + SalaryObservation

### RecommendationEngine
Genera oportunidades desbloqueadas y rutas de carrera.
- Input: Profile, skill gaps, market data
- Output: UnlockedOpportunity[], CareerPath[]

## Patrón de inyección de dependencias

Los servicios deben recibir repositorios (no crearlos internamente).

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

## Integración en endpoint

Cuando `/v1/analyze` se implemente:

```python
@router.post("/analyze")
async def analyze_cv(
    request: AnalyzeRequest,
    session: AsyncSession = Depends(get_session),
    llm: LLMClient = Depends(get_llm),  # get_llm: todavía no existe (14.E)
):
    # Instanciar servicios con inyección de dependencias.
    # `llm` es un LLMClient compartido (singleton del lifespan, subfase 14.E): no se crea ni se
    # cierra por request.
    extractor = CVExtractor(llm, SkillRepository(session))
    scorer = MatchingScorer(JobRepository(session), SkillRepository(session))
    
    # 1. Extract profile from CV
    profile = await extractor.extract(request.cv)
    
    # 2. Query market data for target role
    jobs = await job_repo.get_by_title(request.target.role)
    
    # 3. Calculate fit
    market_fit = await scorer.score(profile, jobs)
    
    # 4. Identify gaps, salary, opportunities (servicios faltantes)
    
    # 5. Return analysis (session auto-commit at this level)
    return AnalyzeResponse(...)
```

## Configuración del LLM (desde app/config.py)

```python
LLM_PROVIDER: str = "groq"  # Provider a usar
LLM_API_KEY: str = ""  # Clave de API
LLM_BASE_URL: str = "https://api.groq.com/openai/v1"
LLM_MODEL: str = "openai/gpt-oss-120b"
LLM_TEMPERATURE: float = 0.1  # Determinístico (bajo)
LLM_MAX_TOKENS: int = 8000  # Margen para modelos con razonamiento
LLM_TIMEOUT: float = 60.0  # Segundos por intento
LLM_TOTAL_TIMEOUT: float = 120.0  # Segundos para toda la llamada (con reintentos)
```

Para activar, coloca tu API key en `.env`:
```
LLM_API_KEY=your_groq_key_here
```

## Próximos pasos

1. Persistir el perfil extraído (subfase 14.E)
2. Crear servicios faltantes (MatchingScorer, etc.)
3. Implementar endpoint `/v1/analyze`

Ver:
- `app/README.md` — Arquitectura general
- `app/api/README.md` — Endpoint que consumirá estos servicios
- `app/repositories/README.md` — Cómo acceder a datos
