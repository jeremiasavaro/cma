# LLM - Language model client

This folder is the only one that knows how to "talk" to a language model (LLM). The rest of the code
(for example CV extraction) asks `LLMClient` for things and doesn't know which provider is behind it.
Today we use **Groq** (OpenAI-compatible API); tomorrow it could be swapped without touching the rest.

## Files

| File | What it's for |
|------|---------------|
| `client.py` | How do I talk to Groq? `LLMClient`: opens/closes the connection, builds the request, sends it and returns text or a dict |
| `retry.py` | When and how much do I retry? Which errors are retried, how many times and how long to wait |
| `parsing.py` | How do I read what the provider answered? HTTP body (with a size cap), strict JSON, `retry-after` header, tokens used, error message |
| `errors.py` | What errors can it raise? The `LLMError` hierarchy and its subclasses |
| `prompts.py` | The texts (prompts) sent to the model |
| `schemas.py` | Internal data shapes (`TokenUsage`, `CompletionResponse`, `StructuredResult`, ...) |
| `__init__.py` | Re-exports `LLMClient`, the errors and the public schemas: `from app.services.llm import LLMClient` |

Project rule: one file, one responsibility; short docstrings that say *what* the
unit does. The background explanation lives here, not in the code.

## Full flow (CV → profile)

```
CV text
   │  prompts.build_cv_extraction_prompt()   builds [system + user]
   ▼
LLMClient.structured_output()                 POST {LLM_BASE_URL}/chat/completions
   │  Groq answers with JSON that satisfies the schema
   ▼
dict  ──►  CVExtractor validates with Pydantic (UserProfile)  ──►  profile with normalized skills
```

The details of the CV side are in [../cv/README.md](../cv/README.md).

## What "structured output" is

Normally an LLM answers with free text, and sometimes that text is "almost" JSON but with errors.
With *structured output* we send it a **JSON schema** (the exact description of the allowed
fields) and Groq **guarantees** that the response satisfies it. We use `strict` mode, which requires:

- every field in `required` (optional ones are declared as `["string", "null"]`);
- `additionalProperties: false` on every object (no extra fields allowed).

The client only checks that the response is a JSON object. The "real" validation
(does it make sense for our `UserProfile`?) is done by the caller with Pydantic, because what a
model returns **is not trusted**.

## Configuration (`app/config.py`, read from `.env`)

| Variable | What it does |
|----------|--------------|
| `LLM_API_KEY` | Groq key (free at https://console.groq.com) |
| `LLM_BASE_URL` | Base URL of the API |
| `LLM_MODEL` | Model (default `openai/gpt-oss-120b`; the `llama-3.x-70b-versatile` ones have already been retired by Groq) |
| `LLM_TEMPERATURE` | Low = more stable answers |
| `LLM_MAX_TOKENS` | Cap on tokens it can generate (default 8000; sent as `max_completion_tokens`). Reasoning models spend part of it on reasoning, hence the headroom |
| `LLM_TIMEOUT` | Maximum seconds per attempt |
| `LLM_TOTAL_TIMEOUT` | Maximum seconds for the whole call: all attempts and waits (default 120). Must be ≥ `LLM_TIMEOUT`. If the next wait would already exceed this cap, there is no wait: the last error is raised |

> If your `.env` has an old `LLM_MODEL`, **it overrides the default**: update it.

## What happens if the API key is missing

The key is checked **at call time**, not at import. That way the app, the tests and
`/v1/health` work without a key. If you call the client without a key,
`LLMConfigurationError` is raised with a clear message and **no request is made**.

## Errors and retries

| Situation | What the client does | Exception |
|-----------|---------------------|-----------|
| 429 (rate limit), 500, 502, 503, timeout, network error (`ConnectError`, `ReadTimeout`, ...) | Retries up to 4 attempts in total (3 retries) or until `LLM_TOTAL_TIMEOUT` runs out, with exponential backoff + jitter; honors the `retry-after` header as a minimum | `LLMTransientError` if attempts or time run out |
| 429 with `retry-after` greater than 60 s | **Doesn't wait or retry**: fails immediately | `LLMTransientError` with `.retry_after` (requested seconds) |
| Other `httpx` error | No retry | `LLMAPIError` |
| 401 (invalid key), 400 (bad request), other 4xx | **No** retry | `LLMAPIError` |
| HTTP response ok but no text or broken JSON | No retry | `LLMResponseError` |
| The model ran out of tokens (`finish_reason="length"`), even if the text comes back empty | No retry | `LLMTruncatedError` (inherits from `LLMResponseError`): the message points to `LLM_MAX_TOKENS` |
| Missing key | No request is made | `LLMConfigurationError` |

They all inherit from `LLMError`: no raw `httpx` error escapes the client. Error messages do **not** include the key or the content
the model generated (it may contain CV data).

## Design details

**Groq contract the client relies on** (verified against the official documentation):

- `POST {LLM_BASE_URL}/chat/completions` with `Authorization: Bearer <key>`.
- `max_completion_tokens` limits generation (`max_tokens` is deprecated).
- Structured outputs: `response_format={"type": "json_schema", ...}` with `"strict": true`.
- Rate limit: HTTP 429 with a `retry-after` header (seconds).
- Errors: `{"error": {"message": ..., "type": ...}}`.

**Time budget** (`retry.py` + `client.py`):

- Each HTTP attempt is bounded by `LLM_TIMEOUT` and the whole call (attempts + waits) by
  `LLM_TOTAL_TIMEOUT`. Each attempt's timeout is trimmed to the time remaining (with a minimum of
  `MIN_ATTEMPT_SECONDS` = 1 s), so the total call doesn't exceed the budget by more than ~1 s.
- If waiting out the `retry-after` would exceed the budget, the wait never starts: the last error is raised.
- A `retry-after` greater than `MAX_RETRY_AFTER_SECONDS` (60 s) is not waited for: it fails immediately and the
  caller decides what to show.
- The wait is exponential backoff with jitter (randomness), never shorter than the server's `retry-after`.

**Safe response reading** (`parsing.py`):

- The body is read as a stream with a 1 MiB cap (`MAX_RESPONSE_BYTES`): LLM responses
  are small, and the cap protects against a hostile server. The declared `Content-Length` is checked and
  so are the bytes actually received.
- JSON is parsed in strict mode: `NaN` and `Infinity` (which are not standard JSON) are rejected.
- Only the provider's `type` and `message` are used to build the error message. Groq's 400
  `json_validate_failed` carries `failed_generation` (the model's raw output, which may be
  CV text), which is why it is never copied.
- If the response has no text, truncation is checked **first**: a reasoning
  model can spend all its tokens thinking and return empty content with
  `finish_reason="length"`; that is `LLMTruncatedError`, not an "empty response" error.

**Client and tests**: the `LLMClient` is created lazily (the HTTP client is built on first
use). Constructor arguments override the settings; `api_key=""` means "no key" (it does not
fall back to the settings). `transport` and `sleep` are test hooks: they allow simulating HTTP and not
actually waiting.

## Token usage

Each result carries its own tokens: `complete()` returns a `CompletionResponse`
(`.content`, `.usage`, `.finish_reason`) and `structured_output()` a `StructuredResult`
(`.data`, `.usage`). That way two concurrent calls never mix up their numbers.
`client.total_usage` is only an accumulator for monitoring; it can't tell you what a
request cost. `TokenUsage` also includes the timings Groq reports (`queue_time`, ...) when
present; if missing they stay `None`.

If `complete()` receives text cut off by the token limit, it returns it anyway but logs a
warning (counts only).

## Example

```python
from app.services.llm.client import LLMClient

async with LLMClient() as llm:
    response = await llm.complete([{"role": "user", "content": "Say hello"}])
    print(response.content, response.usage.total_tokens)

    result = await llm.structured_output(messages, schema, schema_name="my_schema")
    print(result.data, result.usage.total_tokens)
```

## Who closes the client

The client opens a connection pool on first use and it must be released with `async with` or
`await llm.close()`. Creating an `LLMClient` per request without closing it leaves an open pool each time.
If you pass it to `CVExtractor`, the extractor does **not** close it (it's yours); if the extractor creates its
own, it closes it with `extractor.aclose()` (see [../cv/README.md](../cv/README.md)).

> Coming soon (subphase 14.E): a single `LLMClient` created and closed in the FastAPI lifespan and
> injected with `Depends`. It isn't wired up yet.

## Privacy

A CV's text is personal data. This module's logs only show the model and token
counts, never the content of the messages or the responses.

## Tests

`tests/unit/test_llm_client.py` (covers `client.py`, `retry.py` and `parsing.py`) uses `httpx.MockTransport`: no test actually calls Groq.
