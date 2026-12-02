import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from competitorpulse.summaries.llm_client import (
    SUMMARY_MAX_CHARS,
    LlmClient,
    LlmFailure,
    LlmSuccess,
    build_llm_http_client,
)

MESSAGES = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "facts"},
]


def completion(content: Any, **choice: Any) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}, **choice}]}


def make_client(handler: Callable[[httpx.Request], Any], timeout: float = 15.0) -> LlmClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://llm/v1")
    return LlmClient(http, "m", timeout)


def respond(response: httpx.Response, timeout: float = 15.0) -> LlmClient:
    return make_client(lambda request: response, timeout)


async def complete(response: httpx.Response):
    return await respond(response).complete(MESSAGES)


async def test_success_returns_collapsed_text():
    result = await complete(httpx.Response(200, json=completion("  Price dropped\n to $29. ")))
    assert result == LlmSuccess("Price dropped to $29.")


async def test_request_has_only_model_and_messages():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=completion("ok"))

    await make_client(handler).complete(MESSAGES)

    (request,) = seen
    assert json.loads(request.content) == {"model": "m", "messages": MESSAGES}
    assert request.method == "POST"
    assert request.url.path == "/v1/chat/completions"


@pytest.mark.parametrize("base", ["http://llm:4001/v1", "http://llm:4001/v1/"])
async def test_base_url_with_or_without_slash(base):
    async with build_llm_http_client(base, "k", 15) as http:
        request = http.build_request("POST", "chat/completions")
    assert str(request.url) == "http://llm:4001/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer k"


async def test_built_client_does_not_follow_redirects():
    async with build_llm_http_client("http://llm/v1", "k", 15) as http:
        assert http.follow_redirects is False


async def test_mock_server_shape_is_accepted():
    content = 'Mock AI summary (not a real model). Based on what you sent: "Competitor"'
    body = {
        "id": "mock-chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "mock-llm",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "logprobs": None,
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    assert await complete(httpx.Response(200, json=body)) == LlmSuccess(content)


async def test_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    result = await make_client(handler).complete(MESSAGES)
    assert result == LlmFailure("llm_timeout", "no response within 15s", True)


async def test_overall_deadline_is_enforced():
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=completion("late"))

    result = await make_client(handler, timeout=0.05).complete(MESSAGES)
    assert result == LlmFailure("llm_timeout", "no response within 0.05s", True)


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503])
async def test_retryable_statuses(status):
    result = await complete(httpx.Response(status))
    assert result == LlmFailure("llm_error", f"HTTP {status}", True)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 301])
async def test_permanent_statuses(status):
    result = await complete(httpx.Response(status, headers={"Location": "/x"}))
    assert result == LlmFailure("llm_error", f"HTTP {status}", False)


async def test_network_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    result = await make_client(handler).complete(MESSAGES)
    assert result == LlmFailure("llm_error", "ConnectError", True)


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("<html>oops</html>", "body is not JSON"),
        ("", "body is not JSON"),
        ("[" * 100_000, "body is not JSON"),
        ("[]", "unexpected response shape"),
        ('{"choices": []}', "unexpected response shape"),
        ('{"choices": [{"message": {"content": null}}]}', "empty content"),
        ('{"choices": [{"message": {"content": ["a"]}}]}', "unexpected response shape"),
        ('{"choices": [{"message": {"content": "   "}}]}', "empty content"),
        (
            '{"choices": [{"message": {"content": "Cut off"}, "finish_reason": "length"}]}',
            "finish_reason is length",
        ),
    ],
)
async def test_unusable_bodies(body, why):
    result = await complete(httpx.Response(200, content=body.encode()))
    assert result == LlmFailure("llm_unusable_output", why, True)


async def test_non_utf8_body_is_not_json():
    result = await complete(httpx.Response(200, content=b"\xff\xfe\x00"))
    assert result == LlmFailure("llm_unusable_output", "body is not JSON", True)


@pytest.mark.parametrize("finish_reason", ["stop", None])
async def test_accepted_finish_reasons(finish_reason):
    result = await complete(httpx.Response(200, json=completion("ok", finish_reason=finish_reason)))
    assert result == LlmSuccess("ok")


async def test_too_long_text_is_unusable():
    too_long = await complete(httpx.Response(200, json=completion("x" * (SUMMARY_MAX_CHARS + 1))))
    assert too_long == LlmFailure("llm_unusable_output", "longer than 600 characters", True)
    exact = await complete(httpx.Response(200, json=completion("x" * SUMMARY_MAX_CHARS)))
    assert exact == LlmSuccess("x" * SUMMARY_MAX_CHARS)


async def test_length_is_measured_after_collapsing_whitespace():
    padded = "x" * 300 + " " * 500 + "y" * 299
    result = await complete(httpx.Response(200, json=completion(padded)))
    assert result == LlmSuccess("x" * 300 + " " + "y" * 299)


async def test_huge_body_is_unusable_not_a_crash():
    result = await complete(httpx.Response(200, json=completion("x" * 5_000_000)))
    assert result == LlmFailure("llm_unusable_output", "longer than 600 characters", True)
