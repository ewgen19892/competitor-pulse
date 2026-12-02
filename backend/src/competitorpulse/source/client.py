"""HTTP client for the listing source: every expected failure becomes a typed result."""

import asyncio
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import quote

import httpx

DEFAULT_RETRY_AFTER_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class Fetched:
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class NotFound:
    pass


@dataclass(frozen=True, slots=True)
class RateLimited:
    retry_after: float


@dataclass(frozen=True, slots=True)
class FetchFailed:
    outcome: Literal["http_error", "timeout", "network_error", "invalid_response"]
    detail: str


FetchResult = Fetched | NotFound | RateLimited | FetchFailed


class ListingSource(Protocol):
    async def fetch(self, competitor_id: str) -> FetchResult: ...


def _retry_after(header: str | None) -> float:
    """Seconds from a Retry-After header; anything unusable means one second."""
    try:
        seconds = float(header) if header is not None else math.nan
    except ValueError:
        return DEFAULT_RETRY_AFTER_SECONDS
    if not math.isfinite(seconds) or seconds < 0:
        return DEFAULT_RETRY_AFTER_SECONDS
    return seconds


def _format_seconds(seconds: float) -> str:
    return str(int(seconds)) if float(seconds).is_integer() else str(seconds)


class SourceClient:
    def __init__(self, http: httpx.AsyncClient, timeout_seconds: float) -> None:
        self._http = http
        self._timeout_seconds = timeout_seconds

    async def fetch(self, competitor_id: str) -> FetchResult:
        # httpx timeouts are per phase; the deadline bounds the whole request.
        timeout = FetchFailed(
            "timeout", f"no response within {_format_seconds(self._timeout_seconds)}s"
        )
        try:
            async with asyncio.timeout(self._timeout_seconds):
                response = await self._http.get(f"/listings/{quote(competitor_id, safe='')}")
        except TimeoutError, httpx.TimeoutException:
            return timeout
        except httpx.RequestError as exc:
            return FetchFailed("network_error", type(exc).__name__)

        if response.status_code == 404:
            return NotFound()
        if response.status_code == 429:
            return RateLimited(_retry_after(response.headers.get("Retry-After")))
        if response.status_code != 200:
            return FetchFailed("http_error", f"HTTP {response.status_code}")
        try:
            body = json.loads(response.content)
        except ValueError, RecursionError:  # bad syntax or encoding, absurd nesting
            return FetchFailed("invalid_response", "body is not JSON")
        if not isinstance(body, dict):
            return FetchFailed("invalid_response", "body is not a JSON object")
        return Fetched(body)


def build_source_http_client(
    base_url: str, timeout_seconds: float, max_connections: int
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout_seconds,
        limits=httpx.Limits(max_connections=max_connections),
        follow_redirects=False,
    )
