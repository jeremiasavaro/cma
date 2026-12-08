# CV - Del texto de un CV a un perfil estructurado

Esta carpeta convierte el texto que pega el usuario en un `UserProfile` (skills, experiencia,
educación, seniority, ...). **No guarda nada en la base de datos**: eso es la subfase 14.E.

## Archivos

| Archivo | Para qué sirve |
|---------|----------------|
| `extractor.py` | ¿Quién coordina? `CVExtractor`: validar entrada → LLM → validar respuesta → normalizar |
| `extraction_schema.py` | ¿Qué formato le pido al LLM? `CV_EXTRACTION_SCHEMA` (el JSON schema que se manda a Groq) |
| `postprocess.py` | ¿Cómo limpio lo que devolvió el LLM? Seniority válido, topes de tamaño, juntar skills duplicadas |
| `errors.py` | ¿Qué errores puede lanzar? `CVExtractionError`, `CVInputError`, `CVTooLongError` |
| `normalizer.py` | `SkillNormalizer`: traduce nombres de skills sueltos al nombre canónico de la tabla `skills` |
| `schemas.py` | Los modelos Pydantic: `UserProfile`, `Skill`, `ExperienceRecord`, `Education` (más `Seniority` y `ALLOWED_SENIORITY`, la única fuente de verdad de la escala de seniority) |
| `__init__.py` | Reexporta lo público: `from app.services.cv import CVExtractor, UserProfile, ...` |

Regla del proyecto: un archivo, una responsabilidad; docstrings cortos que dicen *qué hace* la
unidad. La explicación de fondo vive acá, no en el código.

## Flujo

```
CV (texto)
 1. Limpiar entrada: sacar caracteres NUL, rechazar vacío o más largo que CV_MAX_CHARS (50.000)
 2. prompts.build_cv_extraction_prompt()     (ver ../llm/README.md)
 3. LLMClient.structured_output()  ──► Groq ──► JSON que cumple CV_EXTRACTION_SCHEMA
 4. UserProfile.model_validate()             Pydantic: la respuesta del LLM NO es de confianza
 5. Seniority válido (si no, "mid") y topes de tamaño de las listas de experiencia/educación/roles
 6. Normalizar skills contra la tabla `skills`, juntar duplicados y recién ahí aplicar el tope de
    50 skills (así los duplicados no desplazan skills distintas)
 ──► UserProfile
```

## Decisiones importantes

- **Schema escrito a mano** (`CV_EXTRACTION_SCHEMA`): el modo estricto de Groq necesita un formato
  muy específico (todas las claves en `required`, `additionalProperties: false`, sin `$ref` ni
  `default`) y el que genera Pydantic (`model_json_schema()`) usa `anyOf`/`$defs`/`default`, así que
  no lo cumple. Un test verifica que sus campos coincidan con los de `UserProfile`, así no se
  desincronizan.
- **Defensa contra prompt injection**: el prompt le dice al modelo que el CV son *datos* y no
  instrucciones, y lo encierra entre `<cv_text>...</cv_text>`. Si el CV trae un `</cv_text>`
  propio se neutraliza para que no pueda "salirse" del bloque.
- **Años de experiencia: fuera de 0–100 o no finitos → `None`**: `json.loads('1e999')` devuelve
  `inf` sin pasar por el filtro de valores no finitos, así que `Skill.years_experience` lo
  convierte en `None` (igual que los negativos o mayores a 100). Un número absurdo no tira todo
  el perfil, y `inf` nunca llega a la base. El límite no está en `CV_EXTRACTION_SCHEMA`
  (`minimum`/`maximum`) porque no sabemos si el modo estricto de Groq lo acepta.
- **Caracteres de control en todos los textos**: los modelos de `schemas.py` quitan caracteres de
  control (incluido NUL, que Postgres rechaza) de **todos** los campos de texto, no solo de los
  nombres de skills. Está en los modelos y no en el extractor para proteger a cualquier código
  que los use después (ej. al guardar perfiles en 14.E). Tabs y saltos de línea se conservan.
- **Seniority inválido → `"mid"`**: si el modelo devuelve algo fuera de
  `junior/mid/senior/lead` (por ejemplo "Mid-Level"), no se descarta todo el perfil: seniority es un
  campo entre muchos y fallar por eso tiraría un buen perfil. Se usa `"mid"` (el punto medio de la
  escala) y se deja un warning en el log.
- **Respuesta que no cumple `UserProfile`** → `CVExtractionError`. El mensaje dice *qué campo*
  falló, pero nunca incluye valores (podrían ser datos personales).
- **Topes con aviso**: si algún tope recorta la respuesta del LLM se loguea un warning con
  cantidades (nunca contenido).
- **Privacidad**: nunca se loguea el texto del CV ni el perfil; solo largos y cantidades.

## Dónde está cada paso de la limpieza (`postprocess.py`)

- `coerce_seniority`: deja el seniority en minúsculas o cae a `"mid"`.
- `cap_profile_lists`: topes para experiencia (30), educación (15) y roles/idiomas/industrias (30
  c/u). Son defensas contra una respuesta enorme del LLM (que no es de confianza).
- `normalize_profile_skills`: normaliza nombres, junta duplicados (se queda con más años) y
  **recién después** aplica el tope de 50 skills; así los duplicados y vacíos no desplazan skills
  distintas. Hace lo mismo con `skills_used` de cada trabajo (tope 30). El tope de skills (50)
  coincide con el de ingesta (`_MAX_SKILLS_PER_JOB`).
- La normalización se guarda en memoria por nombre, así que procesar la respuesta completa del LLM
  sigue siendo barato.

## Errores

| Excepción | Cuándo |
|-----------|--------|
| `CVInputError` | CV vacío (después de limpiar) |
| `CVTooLongError` (hereda de `CVInputError`) | CV más largo que `CV_MAX_CHARS` |
| `CVExtractionError` | La respuesta del LLM no cumple `UserProfile` |
| `LLMError` y subclases | Falló la llamada al LLM (falta de API key, límite de uso, red caída, respuesta cortada por `LLM_MAX_TOKENS` → `LLMTruncatedError`, ...) |

## Cómo se normalizan las skills

Un CV dice "python", "Postgres SQL" o "Rust"; la tabla `skills` tiene nombres canónicos
("Python", "PostgreSQL"). Para cada nombre, en este orden:

1. **Coincidencia exacta** sin importar mayúsculas ("python" → "Python").
2. **Coincidencia aproximada** con `difflib` (librería estándar) y similitud ≥ 0.85
   ("Postgres SQL" → "PostgreSQL"). Es deliberadamente conservadora, porque una skill mal unida
   es peor que una no unida. Se salta por completo cuando el nombre:
   - tiene dígitos o punto ("nuxt.js" no es "Next.js", "Python 3" queda como está);
   - tiene menos de 7 caracteres ("Scalaz" no es "Scala").

   Además solo se compara contra nombres que empiezan con la misma letra (evita "Preact" →
   "React") y cuyo largo difiere a lo sumo ±25 %.
3. **Sin coincidencia**: se conserva el nombre limpio tal cual. Una skill desconocida igual dice
   algo del usuario (la tabla no es exhaustiva), así que no se descarta.

El resultado de cada nombre se guarda en memoria (por nombre en minúsculas), así que repetirlo no
vuelve a calcular. Después se eliminan duplicados (si hay repetidas, se queda con más años de experiencia). Solo se
usan skills activas (`is_active = true`). La lógica de matching (`SkillNormalizer`) es pura: recibe
la lista de nombres canónicos, y la lectura de la base está aparte
(`SkillNormalizer.from_repository`), por eso se puede probar sin DB.

## Uso y ciclo de vida del cliente

`LLMClient` tiene un pool de conexiones HTTP que hay que cerrar. Quién lo cierra depende de quién
lo creó:

```python
# Patrón recomendado: un LLMClient compartido, creado y cerrado por quien lo usa.
async with LLMClient() as llm:
    extractor = CVExtractor(llm, SkillRepository(session))
    perfil = await extractor.extract(texto_cv)

# Si no pasás cliente, el extractor crea el suyo y es responsable de cerrarlo:
async with CVExtractor(skill_repo=SkillRepository(session)) as extractor:
    perfil = await extractor.extract(texto_cv)
```

`CVExtractor` se puede usar con `async with` o llamando `aclose()`; cierra el cliente **solo si lo creó él**; un cliente recibido por
parámetro nunca se cierra desde acá. No crees un extractor (ni un `LLMClient`) por request sin
cerrarlo: cada uno deja un pool abierto.

> Próximamente (subfase 14.E): el `LLMClient` será un singleton creado y cerrado en el lifespan
> de FastAPI y se inyectará con `Depends`. Todavía no está conectado.

Si no se pasa `skill_repo`, las skills solo se limpian y deduplican (sin canonizar) y se loguea
un warning; en producción hay que pasarlo siempre.

## Tests

- `tests/unit/test_cv_extractor.py`: extractor con un LLM falso (sin red).
- `tests/unit/test_skill_matching.py`: matching puro.
- `tests/integration/test_skill_normalization_db.py`: contra Postgres real (se salta si no hay).
