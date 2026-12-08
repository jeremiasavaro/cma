# Market - El "recorte de mercado" para un rol objetivo

Dado un rol objetivo (por ejemplo "Backend Engineer"), esta carpeta devuelve dos cosas:

1. Las ofertas de trabajo recientes que se parecen a ese rol.
2. Cuánta demanda tiene cada skill dentro de esas ofertas.

A eso lo llamamos el **market slice** (recorte de mercado). Es solo lectura: **no escribe en la base
de datos ni toca la ingesta** (la ingesta es lo que carga las ofertas; esto solo las consulta).

## Archivos

| Archivo | Para qué sirve |
|---------|----------------|
| `service.py` | La puerta de entrada: `MarketService.get_market_slice(...)`. Junta búsqueda + demanda y devuelve un `MarketSlice` |
| `job_search.py` | Busca las ofertas que coinciden con el rol y los filtros. **Es el único archivo que sabe cómo se hace el matching** |
| `demand.py` | Cuenta qué fracción de las ofertas pide cada skill. Es código puro: no usa la base de datos |
| `schemas.py` | Los modelos Pydantic de entrada y salida (`MarketCriteria`, `MatchedJob`, `JobSearchResult`, `SkillDemand`, `MarketSlice`) |
| `__init__.py` | Reexporta lo público con imports perezosos (PEP 562), igual que `cv/` y `llm/`: importar `demand` o `schemas` no carga SQLAlchemy |

## Flujo

```
role + location? + work_mode? + skills?
 1. MarketCriteria                          (schemas.py)
 2. job_search.search_jobs(session, criteria)
      ├─ filtra por ventana de 30 días
      ├─ el título debe contener las palabras clave del rol
      ├─ aplica filtros opcionales (ubicación, modalidad, skills)
      └─ devuelve las ofertas (con sus skills) + cuántas coincidieron en total
 3. demand.compute_skill_demand(ofertas)    cuenta skills sobre esas ofertas
 ──► MarketSlice
```

La sesión de base de datos se inyecta en el constructor (`MarketService(session)`), igual que en los
repositorios. El servicio solo hace consultas: no hace `commit` (la regla del proyecto es que el
límite de la transacción lo maneja quien creó la sesión, ver `app/repositories/base.py`).

## Matching MVP por palabras clave (y sus límites)

Reglas actuales, todas dentro de `job_search.py`:

- El rol se pasa a minúsculas y se parte en palabras ("Senior Backend Engineer" → `backend`, `engineer`).
- **Palabras de nivel o relleno se ignoran** (`senior`, `sr`, `junior`, `jr`, `mid`, `lead`, `staff`,
  `principal`, `and`, `of`, `the`, `a`): una oferta "Backend Engineer" sirve igual para quien busca
  "Senior Backend Engineer". Si el rol tiene *solo* esas palabras (ej. "Senior"), se usan igual para
  no terminar pidiendo nada.
- **Todas** las palabras restantes deben aparecer en el título (AND), sin importar mayúsculas
  (`ILIKE '%palabra%'`). Los caracteres comodín (`%`, `_`) que escriba el usuario se escapan.
- Si el rol no tiene ninguna palabra útil (solo símbolos), el resultado es vacío; nunca "todas las ofertas".
- Filtros opcionales, siempre combinados con AND:
  - `location`: el texto aparece dentro de `Job.location` (es texto libre: "Remote - Americas",
    "Buenos Aires, Argentina").
  - `work_mode`: igual a `remote`, `hybrid` u `onsite` (sin importar mayúsculas).
  - `skills`: la oferta tiene **al menos una** de esas skills. El modelo tiene `JobSkill.is_required`,
    pero la ingesta hoy nunca lo marca, así que "tiene la skill" significa "está vinculada a la oferta".
- Se devuelven hasta 1000 ofertas, ordenadas por `posted_at` descendente (las que no tienen `posted_at`
  van al final) y, si empatan, por `id`. **No** se ordenan por `last_seen_at`. `total_count` siempre dice
  cuántas coincidieron en total; si es mayor que las devueltas, las estadísticas se calculan sobre las
  devueltas (`sample_size`).
- Límites de entrada (`MarketCriteria`): `role`, `location` y `work_mode` hasta 200 caracteres; hasta 50
  skills de hasta 100 caracteres cada una; del rol se usan como máximo las primeras 10 palabras útiles.
  Los textos se recortan (`strip`): `location`, `work_mode` o skills en blanco equivalen a "sin filtro" y
  un `role` en blanco es inválido. Los errores de validación no repiten el texto recibido.
- **Si se pasa un filtro de `skills`, la demanda es condicional a ese filtro.** Todas las ofertas
  devueltas tienen al menos una de esas skills, así que las skills del filtro aparecen cerca del 100 %
  por construcción. Quien consuma `demand` debe saberlo: no es la demanda general del rol.

**Límites conocidos** (esto es lo que más importa saber):

- **No hay matching semántico.** "Desarrollador Backend" **no** encuentra "Backend Engineer", ni
  "Software Engineer (Python)" encuentra "Backend Developer". Es solo texto. La búsqueda semántica
  con embeddings está planificada en la subfase 14.B.2 (issue #8).
- Como es búsqueda por subtexto, palabras muy cortas dan falsos positivos (`go` aparece en
  "Google" o "Mongo"), y "engineer" también coincide con "Engineering".
- Los sinónimos y traducciones no se reconocen.
- `.NET` se parte como `net` (se descarta el punto inicial), y `net` puede coincidir con títulos que
  no tienen nada que ver (`Internet`, `Network`).
- Los vínculos de skills ignoran `JobSkill.confidence` y `JobSkill.source`: todos cuentan igual.

**Por qué todo esto está aislado en `job_search.py`:** cuando llegue la búsqueda por embeddings, se
reemplaza ese archivo y nada más. Su contrato es: `search_jobs(session, criteria, as_of=None)` →
`JobSearchResult` (lista de `MatchedJob` + `total_count`). Ni `service.py`, ni `demand.py`, ni los
schemas saben que hoy se usan palabras clave.

## Ventana de 30 días

Solo cuentan las ofertas con `Job.last_seen_at >= corte`, donde el corte es la medianoche UTC de hoy
menos 30 días. Es la misma regla (y la misma constante `DEFAULT_RECENCY_DAYS`) que usa
`app/ingestion/snapshots/manager.py`, así este recorte y los snapshots diarios cuentan las mismas
ofertas. `last_seen_at` es la última vez que la ingesta vio la oferta en la API; si una oferta
desaparece, a los 30 días deja de contar y no infla las estadísticas para siempre. El resultado trae
`since` (el corte usado) y `recency_days` (lo informa `search_jobs`, no el servicio) para que se sepa de
qué período hablan los números.

**`as_of` solo mueve el corte de la ventana; NO es una foto histórica.** Con `as_of` en el pasado se
calcula el corte de esa fecha, pero se siguen viendo ofertas cuyo `last_seen_at` es posterior a `as_of`
(la tabla guarda solo el último estado de cada oferta). Para historia real están los snapshots.

## Demanda de skills

Para cada skill: cuántas de las ofertas encontradas la piden (`job_count`) y qué fracción es
(`frequency`, entre 0 y 1). Una skill repetida dentro de una misma oferta cuenta una sola vez. El
orden es siempre el mismo: mayor frecuencia primero, y si empatan, por nombre.

**Por qué cada número viaja con su tamaño de muestra (`sample_size`):** "el 80 % de las ofertas pide
Python" significa cosas muy distintas si son 5 ofertas o 500. Sin el tamaño de la muestra un
porcentaje parece un hecho cuando puede ser ruido. Por eso `SkillDemand` y `MarketSlice` siempre
incluyen `sample_size`, y la capa que muestre los resultados puede avisar cuando la muestra es chica.
Si no hay ofertas, `sample_size` es 0 y la lista de skills queda vacía (sin dividir por cero).
