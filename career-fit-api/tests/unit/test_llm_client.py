"""Unit tests for app.services.llm.client — all HTTP is faked with httpx.MockTransport.

No request ever leaves the process and no real API key is used. Retry sleeps
are recorded instead of awaited, so retry tests run instantly.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.services.llm.client import LLMClient
from app.services.llm.errors import (
    LLMAPIError,
    LLMConfigurationError,
    LLMResponseError,
    LLMTransientError,
    LLMTruncatedError,
)
from app.services.llm.parsing import MAX_RESPONSE_BYTES
from app.services.llm.retry import MAX_ATTEMPTS, MAX_RETRY_AFTER_SECONDS

MESSAGES = [{"role": "user", "content": "hello"}]
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["x"],
    "properties": {"x": {"type": "integer"}},
}


def completion(content: str = "hi", **extra: Any) -> dict[str, Any]:
    """A minimal chat.completion body."""
    body: dict[str, Any] = {
        "model": "test-model",
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    body.update(extra)
    return body


def make_client(
    handler: Callable[[httpx.Request], httpx.Response], api_key: str = "test-key"
) -> tuple[LLMClient, list[float]]:
    """A client on a MockTransport plus the list of recorded retry sleeps."""
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = LLMClient(
        api_key=api_key,
        base_url="https://llm.test/v1",
        model="test-model",
        timeout=5.0,
        transport=httpx.MockTransport(handler),
        sleep=fake_sleep,
    )
    return client, sleeps


def error_body(message: str = "boom", type_: str = "some_error") -> dict[str, Any]:
    return {"error": {"message": message, "type": type_}}


async def test_complete_success_sends_expected_request() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json=completion("hello back"))

    client, _ = make_client(handler)
    assert (await client.complete(MESSAGES)).content == "hello back"
    await client.close()

    assert seen["url"] == "https://llm.test/v1/chat/completions"
    assert seen["auth"] == "Bearer test-key"
    payload = seen["payload"]
    assert payload["model"] == "test-model"
    assert payload["messages"] == MESSAGES
    # The deprecated `max_tokens` must not be sent.
    assert "max_completion_tokens" in payload
    assert "max_tokens" not in payload


async def test_structured_output_builds_strict_schema_and_parses() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json=completion('{"x": 3}'))

    client, _ = make_client(handler)
    result = await client.structured_output(MESSAGES, SCHEMA, schema_name="thing")

    assert result.data == {"x": 3}
    assert result.usage is not None and result.usage.total_tokens == 15
    assert seen["payload"]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "thing", "strict": True, "schema": SCHEMA},
    }


@pytest.mark.parametrize(
    "content",
    ["not json at all", "[1, 2]", '{"x": NaN}'],
    ids=["garbage", "not-an-object", "nan-token"],
)
async def test_structured_output_rejects_unusable_content(content: str) -> None:
    client, _ = make_client(lambda _: httpx.Response(200, json=completion(content)))
    with pytest.raises(LLMResponseError):
        await client.structured_output(MESSAGES, SCHEMA)


async def test_structured_output_rejects_truncated_reply() -> None:
    body = completion('{"x": 1')
    body["choices"][0]["finish_reason"] = "length"
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    with pytest.raises(LLMTruncatedError, match="LLM_MAX_TOKENS"):
        await client.structured_output(MESSAGES, SCHEMA)


@pytest.mark.parametrize("content", ["", None, "   "])
async def test_empty_content_with_length_finish_is_reported_as_truncation(
    content: str | None,
) -> None:
    """Reasoning models can burn the whole budget on reasoning and return no text."""
    body = {"choices": [{"message": {"content": content}, "finish_reason": "length"}]}
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    with pytest.raises(LLMTruncatedError, match="LLM_MAX_TOKENS"):
        await client.structured_output(MESSAGES, SCHEMA)
    with pytest.raises(LLMTruncatedError):
        await client.complete(MESSAGES)


async def test_truncated_error_is_a_response_error() -> None:
    assert issubclass(LLMTruncatedError, LLMResponseError)


async def test_complete_returns_cut_off_text_and_logs_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = completion("partial SECRET text")
    body["choices"][0]["finish_reason"] = "length"
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    with caplog.at_level("WARNING", logger="app.services.llm.client"):
        response = await client.complete(MESSAGES)
    assert response.content == "partial SECRET text"
    assert response.finish_reason == "length"
    assert "cut off" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize(
    "body",
    [{"choices": []}, {"choices": [{"message": {"content": None}}]}, {"nope": 1}],
)
async def test_missing_content_raises_response_error(body: dict[str, Any]) -> None:
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    with pytest.raises(LLMResponseError):
        await client.complete(MESSAGES)


async def test_missing_api_key_raises_before_any_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no HTTP request expected without an API key")

    client, _ = make_client(handler, api_key="   ")
    with pytest.raises(LLMConfigurationError, match="LLM_API_KEY"):
        await client.complete(MESSAGES)


def test_constructing_client_does_not_require_api_key() -> None:
    LLMClient(api_key="")  # must not raise: the key is only checked at call time


async def test_429_retries_and_honors_retry_after() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": "7"}, json=error_body("slow down"))
        return httpx.Response(200, json=completion("ok"))

    client, sleeps = make_client(handler)
    assert (await client.complete(MESSAGES)).content == "ok"
    assert calls == 2
    assert len(sleeps) == 1
    assert sleeps[0] >= 7


async def test_retry_after_over_the_cap_fails_fast_without_sleeping() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"retry-after": "86400"})

    client, sleeps = make_client(handler)
    with pytest.raises(LLMTransientError) as exc_info:
        await client.complete(MESSAGES)
    assert calls == 1
    assert sleeps == []
    assert exc_info.value.retry_after == 86400
    assert exc_info.value.status_code == 429


async def test_retry_after_at_the_cap_is_still_waited_out() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": str(MAX_RETRY_AFTER_SECONDS)})
        return httpx.Response(200, json=completion())

    client, sleeps = make_client(handler)
    await client.complete(MESSAGES)
    assert sleeps[0] >= MAX_RETRY_AFTER_SECONDS


async def test_sleep_that_would_overrun_the_budget_is_not_started() -> None:
    """retry-after 50s with a 5s budget: stop right away instead of sleeping then failing."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"retry-after": "50"})

    async def forbidden_sleep(seconds: float) -> None:
        pytest.fail(f"must not sleep {seconds}s past the budget")

    client = LLMClient(
        api_key="k",
        base_url="https://llm.test/v1",
        total_timeout=5.0,
        transport=httpx.MockTransport(handler),
        sleep=forbidden_sleep,
    )
    with pytest.raises(LLMTransientError) as exc_info:
        await client.complete(MESSAGES)
    assert calls == 1
    assert exc_info.value.retry_after == 50


async def test_total_timeout_stops_retrying_before_max_attempts() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json=error_body("down"))

    async def slow_sleep(seconds: float) -> None:
        await asyncio.sleep(0.06)  # longer than the 0.05s total budget below

    client = LLMClient(
        api_key="k",
        base_url="https://llm.test/v1",
        total_timeout=0.05,
        transport=httpx.MockTransport(handler),
        sleep=slow_sleep,
    )
    with pytest.raises(LLMTransientError):
        await client.complete(MESSAGES)
    assert calls < MAX_ATTEMPTS


async def test_500_is_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(500, json=error_body())
        return httpx.Response(200, json=completion("recovered"))

    client, sleeps = make_client(handler)
    assert (await client.complete(MESSAGES)).content == "recovered"
    assert calls == 3
    assert len(sleeps) == 2


async def test_transport_error_is_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json=completion("ok"))

    client, _ = make_client(handler)
    assert (await client.complete(MESSAGES)).content == "ok"
    assert calls == 2


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("bad peer"),
    ],
    ids=["connect", "read-timeout", "protocol"],
)
async def test_persistent_transport_error_becomes_llm_transient_error(
    error: httpx.TransportError,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise error

    client, _ = make_client(handler)
    with pytest.raises(LLMTransientError) as exc_info:
        await client.complete(MESSAGES)
    assert calls == MAX_ATTEMPTS
    assert isinstance(exc_info.value.__cause__, httpx.TransportError)
    assert "refused" not in str(exc_info.value)  # class name only, no raw httpx text


async def test_overall_attempt_timeout_persisting_becomes_llm_transient_error() -> None:
    calls = 0

    async def hang(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await asyncio.sleep(10)
        raise AssertionError("unreachable")

    client = LLMClient(
        api_key="k",
        base_url="https://llm.test/v1",
        timeout=0.01,
        transport=httpx.MockTransport(hang),
        sleep=lambda _: asyncio.sleep(0),
    )
    with pytest.raises(LLMTransientError, match="timed out"):
        await client.complete(MESSAGES)
    assert calls == MAX_ATTEMPTS


async def test_other_httpx_errors_become_llm_api_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TooManyRedirects("loop")

    client, sleeps = make_client(handler)
    with pytest.raises(LLMAPIError) as exc_info:
        await client.complete(MESSAGES)
    assert not isinstance(exc_info.value, LLMTransientError)
    assert sleeps == []  # not retried


async def test_persistent_503_raises_transient_error_after_max_attempts() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json=error_body("down"))

    client, _ = make_client(handler)
    with pytest.raises(LLMTransientError) as exc_info:
        await client.complete(MESSAGES)
    assert calls == MAX_ATTEMPTS
    assert exc_info.value.status_code == 503


async def test_401_is_not_retried_and_is_typed() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(401, json=error_body("Invalid API Key", "invalid_request_error"))

    client, sleeps = make_client(handler)
    with pytest.raises(LLMAPIError) as exc_info:
        await client.complete(MESSAGES)
    assert not isinstance(exc_info.value, LLMTransientError)
    assert exc_info.value.status_code == 401
    assert calls == 1
    assert sleeps == []
    assert "test-key" not in str(exc_info.value)


async def test_400_is_not_retried_and_does_not_leak_failed_generation() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": "Generated JSON does not match the expected schema",
                    "type": "invalid_request_error",
                    "failed_generation": "SECRET CV CONTENT",
                }
            },
        )

    client, _ = make_client(handler)
    with pytest.raises(LLMAPIError, match="does not match") as exc_info:
        await client.structured_output(MESSAGES, SCHEMA)
    assert calls == 1
    assert exc_info.value.status_code == 400
    assert "SECRET CV CONTENT" not in str(exc_info.value)


async def test_oversized_response_is_rejected() -> None:
    client, _ = make_client(lambda _: httpx.Response(200, content=b"x" * (MAX_RESPONSE_BYTES + 1)))
    with pytest.raises(LLMAPIError, match="cap"):
        await client.complete(MESSAGES)


async def test_declared_content_length_over_the_cap_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Length": str(MAX_RESPONSE_BYTES + 1)}, content=b"{}"
        )

    client, _ = make_client(handler)
    with pytest.raises(LLMAPIError, match="declares"):
        await client.complete(MESSAGES)


async def test_non_json_success_body_raises_api_error() -> None:
    client, _ = make_client(lambda _: httpx.Response(200, text="<html>gateway</html>"))
    with pytest.raises(LLMAPIError, match="Non-JSON"):
        await client.complete(MESSAGES)


async def test_usage_with_groq_timing_fields_and_accumulation() -> None:
    body = completion()
    body["usage"].update(
        queue_time=0.01,
        prompt_time=0.02,
        completion_time=0.5,
        total_time=0.53,
        some_future_field={"a": 1},
    )
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    first = await client.complete(MESSAGES)
    await client.complete(MESSAGES)

    usage = first.usage
    assert usage is not None
    assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (10, 5, 15)
    assert usage.queue_time == 0.01
    assert usage.total_time == 0.53
    assert client.total_usage.total_tokens == 30


async def test_concurrent_calls_each_get_their_own_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        tokens = json.loads(request.content)["messages"][0]["content"]
        body = completion(tokens)
        body["usage"] = {"prompt_tokens": int(tokens), "completion_tokens": 0}
        return httpx.Response(200, json=body)

    client, _ = make_client(handler)
    results = await asyncio.gather(
        *(client.complete([{"role": "user", "content": str(n)}]) for n in (3, 5, 7))
    )
    assert [r.usage.total_tokens for r in results if r.usage] == [3, 5, 7]
    assert client.total_usage.total_tokens == 15
    assert not hasattr(client, "last_usage")


async def test_usage_without_timing_fields_or_total() -> None:
    body = completion()
    body["usage"] = {"prompt_tokens": 4, "completion_tokens": 6}
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    response = await client.complete(MESSAGES)

    usage = response.usage
    assert usage is not None
    assert usage.total_tokens == 10  # derived from the parts when missing
    assert usage.queue_time is None and usage.total_time is None


@pytest.mark.parametrize("usage", [None, "weird", {"prompt_tokens": "x", "total_time": -1}])
async def test_garbage_usage_never_breaks_the_call(usage: Any) -> None:
    body = completion()
    body["usage"] = usage
    client, _ = make_client(lambda _: httpx.Response(200, json=body))
    assert (await client.complete(MESSAGES)).content == "hi"
