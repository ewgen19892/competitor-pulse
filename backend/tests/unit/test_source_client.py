import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from competitorpulse.source.client import (
    Fetched,
    FetchFailed,
    NotFound,
    RateLimited,
    SourceClient,
    build_source_http_client,
)


def make_client(handler: Callable[[httpx.Request], Any], timeout: float = 10.0) -> SourceClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://source")
    return SourceClient(http, timeout)


def respond(response: httpx.Response) -> SourceClient:
    return make_client(lambda request: response)


async def test_200_object_is_fetched():
    payload = {"title": "A", "price": "$5/mo", "n": 1}
    result = await respond(httpx.Response(200, json=payload)).fetch("c1")
    assert result == Fetched(payload)


async def test_404_is_not_found():
    assert await respond(httpx.Response(404)).fetch("c1") == NotFound()


async def test_429_carries_retry_after():
    result = await respond(httpx.Response(429, headers={"Retry-After": "3"})).fetch("c1")
    assert result == RateLimited(3.0)


@pytest.mark.parametrize("header", [None, "soon", ""])
async def test_429_without_usable_header_waits_one_second(header):
    headers = {} if header is None else {"Retry-After": header}
    result = await respond(httpx.Response(429, headers=headers)).fetch("c1")
    assert result == RateLimited(1.0)


@pytest.mark.parametrize("status", [500, 502, 503, 301, 400, 418])
async def test_other_statuses_are_http_errors(status):
    result = await respond(httpx.Response(status, headers={"Location": "/x"})).fetch("c1")
    assert result == FetchFailed("http_error", f"HTTP {status}")


async def test_html_error_page_is_an_http_error():
    response = httpx.Response(
        502, text="<html>Bad Gateway</html>", headers={"content-type": "text/html"}
    )
    assert await respond(response).fetch("c1") == FetchFailed("http_error", "HTTP 502")


def raiser(exc: Exception):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


async def test_timeout():
    result = await make_client(raiser(httpx.ReadTimeout("slow"))).fetch("c1")
    assert result == FetchFailed("timeout", "no response within 10s")


async def test_overall_deadline_is_enforced():
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json={})

    result = await make_client(handler, timeout=0.05).fetch("c1")
    assert result == FetchFailed("timeout", "no response within 0.05s")


async def test_connection_failure():
    result = await make_client(raiser(httpx.ConnectError("refused"))).fetch("c1")
    assert result == FetchFailed("network_error", "ConnectError")


async def test_200_with_non_json_body():
    result = await respond(httpx.Response(200, content=b"<html>hi</html>")).fetch("c1")
    assert result == FetchFailed("invalid_response", "body is not JSON")


async def test_200_with_undecodable_body():
    result = await respond(httpx.Response(200, content=b"\xff\xfe\x00")).fetch("c1")
    assert result == FetchFailed("invalid_response", "body is not JSON")


async def test_200_with_absurdly_nested_body():
    result = await respond(httpx.Response(200, content=b"[" * 100_000)).fetch("c1")
    assert result == FetchFailed("invalid_response", "body is not JSON")


@pytest.mark.parametrize("body", ["[]", "5", "null", '"text"'])
async def test_200_with_non_object_json(body):
    result = await respond(httpx.Response(200, content=body)).fetch("c1")
    assert result == FetchFailed("invalid_response", "body is not a JSON object")


async def test_id_is_sent_as_one_encoded_segment():
    paths: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.raw_path)
        return httpx.Response(404)

    client = make_client(handler)
    await client.fetch("a.b_c-1")
    await client.fetch("a/b")
    assert paths == [b"/listings/a.b_c-1", b"/listings/a%2Fb"]


async def test_built_client_does_not_follow_redirects():
    http = build_source_http_client("http://source", 10.0, 3)
    try:
        assert http.follow_redirects is False
        assert str(http.base_url) == "http://source"
        assert http.timeout == httpx.Timeout(10.0)
    finally:
        await http.aclose()
