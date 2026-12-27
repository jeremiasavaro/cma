# Matching - Qué tan bien encaja un perfil con el mercado

Recibe dos cosas que ya están armadas:

1. El **perfil del CV** (`UserProfile`, de `app/services/cv`).
2. El **recorte de mercado** (`MarketSlice`, de `app/services/market`).

Y devuelve un `MatchResult` con el puntaje de encaje y la lista de skills que faltan.

Es un servicio **puro**: no usa la base de datos, ni el LLM, ni red. Solo recibe objetos y devuelve
objetos, así que se puede probar sin nada levantado.

## Archivos

| Archivo | Para qué sirve |
|---------|----------------|
| `service.py` | La puerta de entrada: `compute_match(profile, market)` |
| `skill_match.py` | Separa las skills del mercado en "las que tengo" y "las que me faltan" |
| `scoring.py` | Las fórmulas de `current` y `potential`, y la confianza |
| `gaps.py` | Ordena las skills que faltan y les pone `importance` y `priority` |
| `schemas.py` | Los modelos de salida: `MatchResult` y `SkillGapItem` |
| `__init__.py` | Reexporta lo público con imports perezosos (PEP 562), igual que `cv/`, `llm/` y `market/` |

## Cómo se comparan los nombres

La clave de comparación (`canonical()`) normaliza el texto con NFKC, quita espacios en los bordes y
pasa a minúsculas "plegadas" (`casefold`). Así `"python"` = `"Python"`, `"STRASSE"` = `"Straße"` y
`"Café"` es igual con la é compuesta o descompuesta. No hay matching aproximado.

- Los nombres del mercado son los que están guardados en los vínculos oferta-skill. **No se garantiza
  que vengan normalizados** aguas arriba; por eso este servicio se defiende deduplicando.
- Las skills del usuario que no aparecen en el mercado se ignoran: ni suman ni restan.
- Una skill cuyo nombre queda vacío tras normalizar se **descarta de ambos lados**: nunca matchea ni
  es un gap.

### Duplicados del mercado

Las skills del mercado se deduplican **una sola vez** por nombre canónico (`dedupe_market`),
quedándose con la de mayor frecuencia (si empatan, la de nombre menor). Esa vista deduplicada se usa
para todo: numerador y denominador de la cobertura, gaps y `potential`. Esa es la invariante: el
numerador nunca cuenta algo que el denominador no cuenta.

## Las fórmulas

**current** = suma de la frecuencia de las skills del mercado que tengo ÷ suma de la frecuencia de
TODAS las skills del mercado.

Ejemplo: el mercado pide Python 70%, Docker 55%, Kubernetes 30%. Tengo Python y Docker:

```
current = (70 + 55) / (70 + 55 + 30) = 125 / 155 = 0.81
```

**potential** = el mismo cálculo, pero suponiendo que aprendo las **5 skills faltantes más
demandadas**. Si cerrara todos los gaps daría siempre 1.0 (no informa nada), así que se usa el top 5
como un horizonte de aprendizaje realista. Con menos de 5 gaps se cuentan todos.

**breakdown** hoy tiene un solo componente, `{"skills": current}` (clave `BREAKDOWN_SKILLS`). Es un diccionario para poder
agregar más (experiencia, seniority) sin romper el formato.

## Sin datos utilizables

Hay "sin datos utilizables" si `sample_size == 0`, **o** el mercado no tiene skills, **o** ninguna
skill tiene frecuencia > 0. En ese caso, sin importar el `sample_size`:
`current = 0.0`, `potential = 0.0`, `breakdown = {"skills": 0.0}`, `skill_gaps = []` y
`confidence = "low"`. Nunca se divide por cero.

**Contrato para quien consume el resultado:** `confidence = low` **Y** `skill_gaps` vacío **Y**
`current = 0.0` ⇒ no hay datos utilizables, **no** es un mal candidato.

## Confianza

Se calcula en un solo lugar, `confidence_for(sample_size, has_data)`, y la usan todos los caminos.
Depende de cuántas ofertas respaldan las estadísticas (`sample_size`):

| Caso | confidence |
|------|------------|
| Sin datos utilizables (excepción, gana sobre el resto) | `low` |
| `sample_size` >= 100 | `high` |
| `sample_size` >= 30 | `medium` |
| `sample_size` < 30 | `low` |

## Gaps: `importance` vs `priority`

Los gaps salen ordenados por frecuencia descendente y, si empatan, por nombre canónico ascendente.
Las skills con frecuencia 0 no son gaps. La lista **no tiene tope**: limitarla es trabajo de la capa
de API (solo `potential` usa el top 5).

- `importance` es una etiqueta por frecuencia: `high` >= 0.5, `medium` >= 0.25, `low` el resto.
- `priority` es un número (0..1). Hoy es igual a `market_frequency`.

Son campos **separados a propósito**: más adelante `priority` pasará a ponderar la demanda por el
esfuerzo de aprendizaje (estimado por el LLM, subfase 14.E) y así el esquema no se rompe.
`estimated_learning_weeks` queda reservado para esa estimación y hoy siempre es `None`.

## Límites conocidos

- **Seniority y años de experiencia no pesan todavía.** Solo cuenta si tenés la skill o no.
  `breakdown` está pensado para sumar esos componentes.
- **Todas las menciones de skill valen igual.** Hoy no se distingue "requerida" de "deseable"
  porque `JobSkill.is_required` nunca se completa al ingerir (issue en GitHub, relacionado con #20).
- **`estimated_learning_weeks` siempre es `None`** hasta la pasada con LLM.
