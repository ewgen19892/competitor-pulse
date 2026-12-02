"""Thin client for an OpenAI-compatible Chat Completions endpoint.

Every expected failure becomes a typed result; retries and budget belong to the caller.
"""

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypedDict

import httpx
from pydantic import BaseModel, Field, ValidationError

SUMMARY_MAX_CHARS: Final = 600
_RETRYABLE_STATUSES: Final = frozenset({408, 429})


class ChatMessage(TypedDict):
    role: Literal["system", "user"]
    content: str


@dataclass(frozen=True, slots=True)
class LlmSuccess:
    text: str


@dataclass(frozen=True, slots=True)
class LlmFailure:
    reason: Literal["llm_timeout", "llm_error", "llm_unusable_output"]
    detail: str
    retryable: bool


LlmResult = LlmSuccess | LlmFailure


class SummaryModel(Protocol):
    async def complete(self, messages: Sequence[ChatMessage]) -> LlmResult: ...


class _Message(BaseModel):
    content: str | None = None


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)


def _format_seconds(seconds: float) -> str:
    return str(int(seconds)) if float(seconds).is_integer() else str(seconds)


def _unusable(why: str) -> LlmFailure:
    return LlmFailure("llm_unusable_output", why, True)


def _validate(content: bytes) -> LlmResult:
    try:
        body = json.loads(content)
    except ValueError, RecursionError:  # bad syntax or encoding, absurd nesting
        return _unusable("body is not JSON")
    try:
        choice = _Completion.model_validate(body).choices[0]
    except ValidationError:
        return _unusable("unexpected response shape")

    text = " ".join((choice.message.content or "").split())
    if not text:
        return _unusable("empty content")
    if choice.finish_reason not in (None, "stop"):
        return _unusable(f"finish_reason is {choice.finish_reason}")
    if len(text) > SUMMARY_MAX_CHARS:
        return _unusable(f"longer than {SUMMARY_MAX_CHARS} characters")
    return LlmSuccess(text)


class LlmClient:
    def __init__(self, http: httpx.AsyncClient, model: str, timeout_seconds: float) -> None:
        self._http = http
        self._model = model
        self._timeout_seconds = timeout_seconds

    async def complete(self, messages: Sequence[ChatMessage]) -> LlmResult:
        # httpx timeouts are per phase; the deadline bounds the whole request.
        timeout = LlmFailure(
            "llm_timeout", f"no response within {_format_seconds(self._timeout_seconds)}s", True
        )
        try:
            async with asyncio.timeout(self._timeout_seconds):
                response = await self._http.post(
                    "chat/completions", json={"model": self._model, "messages": list(messages)}
                )
        except TimeoutError, httpx.TimeoutException:
            return timeout
        except httpx.RequestError as exc:
            return LlmFailure("llm_error", type(exc).__name__, True)

        status = response.status_code
        if 200 <= status < 300:
            return _validate(response.content)
        retryable = status in _RETRYABLE_STATUSES or status >= 500
        return LlmFailure("llm_error", f"HTTP {status}", retryable)


def build_llm_http_client(base_url: str, api_key: str, timeout_seconds: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout_seconds,
        follow_redirects=False,
    )
