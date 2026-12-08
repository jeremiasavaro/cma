# LLM - Cliente de modelos de lenguaje

Esta carpeta es la única que sabe "hablar" con un modelo de lenguaje (LLM). El resto del código
(por ejemplo la extracción de CVs) le pide cosas a `LLMClient` y no sabe qué proveedor hay detrás.
Hoy usamos **Groq** (API compatible con OpenAI); mañana se podría cambiar sin tocar el resto.

## Archivos

| Archivo | Para qué sirve |
|---------|----------------|
| `client.py` | ¿Cómo hablo con Groq? `LLMClient`: abre/cierra la conexión, arma el pedido, lo envía y devuelve texto o un dict |
| `retry.py` | ¿Cuándo y cuánto reintento? Qué errores se reintentan, cuántas veces y cuánto se espera |
| `parsing.py` | ¿Cómo leo lo que respondió el proveedor? Cuerpo HTTP (con tope de tamaño), JSON estricto, header `retry-after`, tokens usados, mensaje de error |
| `errors.py` | ¿Qué errores puede lanzar? La jerarquía `LLMError` y sus subclases |
| `prompts.py` | Los textos (prompts) que se le mandan al modelo |
| `schemas.py` | Formas de datos internas (`TokenUsage`, `CompletionResponse`, `StructuredResult`, ...) |
| `__init__.py` | Reexporta `LLMClient`, los errores y los schemas públicos: `from app.services.llm import LLMClient` |

Regla del proyecto: un archivo, una responsabilidad; docstrings cortos que dicen *qué hace* la
unidad. La explicación de fondo vive acá, no en el código.

## Flujo completo (CV → perfil)

```
texto del CV
   │  prompts.build_cv_extraction_prompt()   arma [system + user]
   ▼
LLMClient.structured_output()                 POST {LLM_BASE_URL}/chat/completions
   │  Groq responde un JSON que cumple el schema
   ▼
dict  ──►  CVExtractor valida con Pydantic (UserProfile)  ──►  perfil con skills normalizadas
```

El detalle de la parte del CV está en [../cv/README.md](../cv/README.md).

## Qué es "structured output"

Normalmente un LLM responde texto libre, y a veces ese texto "casi" es JSON pero con errores.
Con *structured output* le mandamos un **JSON schema** (la descripción exacta de los campos
permitidos) y Groq **garantiza** que la respuesta lo cumple. Usamos el modo `strict`, que exige:

- todos los campos en `required` (los opcionales se declaran como `["string", "null"]`);
- `additionalProperties: false` en cada objeto (no se permiten campos extra).

El cliente solo comprueba que la respuesta sea un objeto JSON. La validación "de verdad"
(¿tiene sentido para nuestro `UserProfile`?) la hace quien llama con Pydantic, porque lo que
devuelve un modelo **no es de confianza**.

## Configuración (`app/config.py`, se lee de `.env`)

| Variable | Qué hace |
|----------|----------|
| `LLM_API_KEY` | Clave de Groq (gratis en https://console.groq.com) |
| `LLM_BASE_URL` | URL base de la API |
| `LLM_MODEL` | Modelo (default `openai/gpt-oss-120b`; los `llama-3.x-70b-versatile` ya fueron dados de baja por Groq) |
| `LLM_TEMPERATURE` | Bajo = respuestas más estables |
| `LLM_MAX_TOKENS` | Tope de tokens que puede generar (default 8000; se envía como `max_completion_tokens`). Los modelos con razonamiento gastan parte en razonar, por eso el margen |
| `LLM_TIMEOUT` | Segundos máximos por intento |
| `LLM_TOTAL_TIMEOUT` | Segundos máximos para toda la llamada: todos los intentos y esperas (default 120). Debe ser ≥ `LLM_TIMEOUT`. Si la próxima espera ya pasaría este tope, no se espera: se lanza el último error |

> Si tu `.env` tiene un `LLM_MODEL` viejo, **pisa el default**: actualizalo.

## Qué pasa si falta la API key

La clave se revisa **al momento de llamar**, no al importar. Así la app, los tests y
`/v1/health` funcionan sin clave. Si llamás al cliente sin clave se lanza
`LLMConfigurationError` con un mensaje claro y **no se hace ninguna request**.

## Errores y reintentos

| Situación | Qué hace el cliente | Excepción |
|-----------|--------------------|-----------|
| 429 (límite de uso), 500, 502, 503, timeout, error de red (`ConnectError`, `ReadTimeout`, ...) | Reintenta hasta 4 intentos en total (3 reintentos) o hasta agotar `LLM_TOTAL_TIMEOUT`, con espera exponencial + aleatoriedad; respeta el header `retry-after` como mínimo | `LLMTransientError` si se agotan los intentos o el tiempo |
| 429 con `retry-after` mayor a 60 s | **No espera ni reintenta**: falla enseguida | `LLMTransientError` con `.retry_after` (segundos pedidos) |
| Otro error de `httpx` | No reintenta | `LLMAPIError` |
| 401 (clave inválida), 400 (request mala), otros 4xx | **No** reintenta | `LLMAPIError` |
| Respuesta HTTP ok pero sin texto o con JSON roto | No reintenta | `LLMResponseError` |
| El modelo se quedó sin tokens (`finish_reason="length"`), aunque el texto venga vacío | No reintenta | `LLMTruncatedError` (hereda de `LLMResponseError`): el mensaje apunta a `LLM_MAX_TOKENS` |
| Falta la clave | No hace request | `LLMConfigurationError` |

Todas heredan de `LLMError`: ningún error crudo de `httpx` sale del cliente. Los mensajes de error **no** incluyen la clave ni el contenido que
el modelo generó (puede contener datos del CV).

## Detalles de diseño

**Contrato de Groq que usa el cliente** (verificado con la documentación oficial):

- `POST {LLM_BASE_URL}/chat/completions` con `Authorization: Bearer <clave>`.
- `max_completion_tokens` limita la generación (`max_tokens` está deprecado).
- Structured outputs: `response_format={"type": "json_schema", ...}` con `"strict": true`.
- Límite de uso: HTTP 429 con header `retry-after` (segundos).
- Errores: `{"error": {"message": ..., "type": ...}}`.

**Presupuesto de tiempo** (`retry.py` + `client.py`):

- Cada intento HTTP está limitado por `LLM_TIMEOUT` y toda la llamada (intentos + esperas) por
  `LLM_TOTAL_TIMEOUT`. El timeout de cada intento se recorta al tiempo que queda (con un mínimo de
  `MIN_ATTEMPT_SECONDS` = 1 s), así la llamada total no se pasa del presupuesto por más de ~1 s.
- Si esperar el `retry-after` pasaría el presupuesto, no se empieza a esperar: se lanza el último error.
- Un `retry-after` mayor a `MAX_RETRY_AFTER_SECONDS` (60 s) no se espera: falla enseguida y el
  llamador decide qué mostrar.
- La espera es backoff exponencial con jitter (aleatoriedad), nunca menor al `retry-after` del servidor.

**Lectura segura de la respuesta** (`parsing.py`):

- El cuerpo se lee en streaming con tope de 1 MiB (`MAX_RESPONSE_BYTES`): las respuestas de un LLM
  son chicas, y el tope protege de un servidor hostil. Se revisa el `Content-Length` declarado y
  también los bytes realmente recibidos.
- El JSON se parsea en modo estricto: `NaN` e `Infinity` (que no son JSON estándar) se rechazan.
- Para armar el mensaje de error solo se usan `type` y `message` del proveedor. El 400
  `json_validate_failed` de Groq trae `failed_generation` (la salida cruda del modelo, que puede ser
  texto del CV), por eso nunca se copia.
- Si la respuesta no tiene texto, se revisa **primero** si fue por truncado: un modelo con
  razonamiento puede gastar todos los tokens pensando y devolver contenido vacío con
  `finish_reason="length"`; eso es `LLMTruncatedError`, no un error de "respuesta vacía".

**Cliente y tests**: el `LLMClient` se crea de forma perezosa (el cliente HTTP se arma en el primer
uso). Los argumentos del constructor pisan a los settings; `api_key=""` significa "sin clave" (no
cae a los settings). `transport` y `sleep` son ganchos para tests: permiten simular HTTP y no
esperar de verdad.

## Uso de tokens

Cada resultado trae sus propios tokens: `complete()` devuelve un `CompletionResponse`
(`.content`, `.usage`, `.finish_reason`) y `structured_output()` un `StructuredResult`
(`.data`, `.usage`). Así dos llamadas concurrentes nunca mezclan sus números.
`client.total_usage` es solo un acumulado para monitoreo; no sirve para saber cuánto costó un
request. `TokenUsage` incluye además los tiempos que reporta Groq (`queue_time`, ...) cuando
existen; si faltan quedan en `None`.

Si `complete()` recibe un texto cortado por el límite de tokens, lo devuelve igual pero deja un
warning en el log (solo cantidades).

## Ejemplo

```python
from app.services.llm.client import LLMClient

async with LLMClient() as llm:
    respuesta = await llm.complete([{"role": "user", "content": "Decime hola"}])
    print(respuesta.content, respuesta.usage.total_tokens)

    resultado = await llm.structured_output(mensajes, schema, schema_name="mi_schema")
    print(resultado.data, resultado.usage.total_tokens)
```

## Quién cierra el cliente

El cliente abre un pool de conexiones al primer uso y hay que liberarlo con `async with` o
`await llm.close()`. Crear un `LLMClient` por request sin cerrarlo deja un pool abierto cada vez.
Si se lo pasás a `CVExtractor`, el extractor **no** lo cierra (es tuyo); si el extractor crea el
suyo, lo cierra con `extractor.aclose()` (ver [../cv/README.md](../cv/README.md)).

> Próximamente (subfase 14.E): un único `LLMClient` creado y cerrado en el lifespan de FastAPI e
> inyectado con `Depends`. Todavía no está conectado.

## Privacidad

El texto de un CV es dato personal. Los logs de este módulo solo muestran modelo y cantidad de
tokens, nunca el contenido de los mensajes ni de las respuestas.

## Tests

`tests/unit/test_llm_client.py` (cubre `client.py`, `retry.py` y `parsing.py`) usa `httpx.MockTransport`: ninguna prueba llama a Groq de verdad.
