"""Provider-independent language model abstraction for the Genie agent.

No vendor SDK is hard-coded. The default provider is ``unconfigured`` and fails
clearly; tests use the deterministic in-process ``ScriptedModel``. A generic
OpenAI-compatible HTTP adapter is available when explicitly configured through
environment settings (``GENIE_LLM_PROVIDER=openai_compatible``, ``GENIE_LLM_MODEL``,
``GENIE_LLM_API_KEY``, ``GENIE_LLM_BASE_URL``). Live provider calls are never made
implicitly and no provider cost assumptions are encoded.
"""

from __future__ import annotations

import asyncio
import email.utils
import inspect
import json
import random
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from backend.app.agents.state import AgentMessage, AgentToolCall

MAX_STREAM_RESPONSE_CHARS = 32_000
MAX_PROVIDER_ATTEMPTS = 3
MAX_PROVIDER_RETRY_SECONDS = 3.0
RETRY_BACKOFF_BASE_SECONDS = 0.15
RETRY_BACKOFF_MAX_SECONDS = 1.0
# Strict overall deadline for one streaming attempt and its retry sequence.
MAX_STREAM_TOTAL_SECONDS = 30.0
# Upper bound for reading a provider HTTP error body.
MAX_PROVIDER_ERROR_BODY_BYTES = 4096


class ModelError(RuntimeError):
    """Safe base error; messages never include credentials or raw provider bodies."""

    code = "MODEL_PROVIDER_UNAVAILABLE"
    safe_message = "The language model provider is unavailable."

    def __init__(self, safe_message: str | None = None, *, code: str | None = None):
        self.safe_message = safe_message or self.safe_message
        if code:
            self.code = code
        super().__init__(self.safe_message)


class ModelUnavailableError(ModelError):
    code = "MODEL_PROVIDER_UNAVAILABLE"
    safe_message = "The language model provider is not available right now."

    def __init__(
        self,
        safe_message: str | None = None,
        *,
        retry_after_seconds: float | None = None,
        retryable: bool = False,
    ):
        super().__init__(safe_message)
        self.retry_after_seconds = retry_after_seconds
        self.retryable = retryable


class ModelNotConfiguredError(ModelError):
    code = "MODEL_PROVIDER_NOT_CONFIGURED"
    safe_message = (
        "Genie chat is unavailable because no AI provider is configured. The site operator "
        "must set GENIE_LLM_PROVIDER, GENIE_LLM_MODEL, GENIE_LLM_API_KEY, and "
        "GENIE_LLM_BASE_URL."
    )


class ModelAuthenticationError(ModelError):
    code = "MODEL_PROVIDER_AUTH_FAILED"
    safe_message = (
        "The AI provider rejected its server-side credentials. The site operator should "
        "check GENIE_LLM_API_KEY and provider access."
    )


class ModelRateLimitError(ModelError):
    code = "MODEL_PROVIDER_RATE_LIMITED"
    safe_message = "The AI provider is rate-limiting requests. Please try again later."

    def __init__(self, *, retry_after_seconds: float | None = None):
        super().__init__()
        self.retry_after_seconds = retry_after_seconds
        self.retryable = retry_after_seconds is not None


class ModelConfigurationError(ModelError):
    code = "MODEL_CONFIGURATION_INVALID"
    safe_message = (
        "The AI provider settings are invalid. The site operator should check "
        "GENIE_LLM_PROVIDER, GENIE_LLM_MODEL, and GENIE_LLM_BASE_URL."
    )


class ModelResponseError(ModelError):
    code = "INVALID_MODEL_RESPONSE"
    safe_message = "The language model returned an invalid response."


class ModelToolCallError(ModelResponseError):
    code = "INVALID_MODEL_TOOL_CALL"
    safe_message = "The language model returned invalid tool-call arguments."


class ModelRequestRejectedError(ModelError):
    """A provider rejected this request; diagnostics exclude its raw message."""

    code = "MODEL_PROVIDER_REQUEST_REJECTED"
    safe_message = "The AI provider rejected the request. Please try again later."

    def __init__(self, *, provider_code: str | None, provider_message: str):
        super().__init__()
        self.provider_code = provider_code
        self.provider_message = provider_message


def _check_provider_response(response: httpx.Response, *, error_body: bytes | None = None) -> None:
    if response.is_success:
        return
    if response.status_code in {401, 403}:
        raise ModelAuthenticationError()
    retry_after = _parse_retry_after(response.headers.get("retry-after"))
    if response.status_code == 429:
        raise ModelRateLimitError(retry_after_seconds=retry_after)
    if response.status_code == 400:
        code, message = _safe_provider_diagnostic(response, error_body)
        raise ModelRequestRejectedError(provider_code=code, provider_message=message)
    if response.status_code == 404:
        raise ModelConfigurationError()
    transient_status = response.status_code in {408, 425, 500, 502, 504}
    transient_503_codes = {
        "UNAVAILABLE",
        "OVERLOADED",
        "TEMPORARILY_UNAVAILABLE",
        "INTERNAL",
    }
    provider_code, _safe_message = _safe_provider_diagnostic(response, error_body)
    retryable_503 = response.status_code == 503 and (
        retry_after is not None or (provider_code or "").upper() in transient_503_codes
    )
    raise ModelUnavailableError(
        retry_after_seconds=retry_after,
        retryable=transient_status or retryable_503,
    )


def _parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value.strip())
        if seconds >= 0 and seconds < float("inf"):
            return seconds
    except (TypeError, ValueError):
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        return max(0.0, (parsed - current).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


async def _wait_for_provider_retry(
    attempt: int,
    retry_started_at: float | None,
    retry_after_seconds: float | None,
) -> tuple[bool, float]:
    """Wait within a strict retry window; a long Retry-After means no retry."""
    if attempt >= MAX_PROVIDER_ATTEMPTS:
        return False, retry_started_at if retry_started_at is not None else time.monotonic()
    now = time.monotonic()
    started = now if retry_started_at is None else retry_started_at
    remaining = MAX_PROVIDER_RETRY_SECONDS - (now - started)
    if remaining <= 0:
        return False, started
    if retry_after_seconds is None:
        ceiling = min(
            RETRY_BACKOFF_MAX_SECONDS,
            RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)),
        )
        delay = random.uniform(ceiling / 2, ceiling)
    else:
        delay = retry_after_seconds
    if delay > remaining:
        return False, started
    await asyncio.sleep(delay)
    return True, started


def _provider_error_body_too_large(response: httpx.Response) -> bool:
    """Return True when the declared error body exceeds the bounded read limit."""
    value = response.headers.get("content-length")
    if value is None:
        return False
    try:
        return int(value) > MAX_PROVIDER_ERROR_BODY_BYTES
    except ValueError:
        return False


async def _close_provider_error_response(response: httpx.Response) -> None:
    try:
        await response.aclose()
    except Exception:
        # Cleanup must not replace the sanitized provider classification.
        return None


async def _read_bounded_provider_error_body(
    response: httpx.Response, *, deadline: float | None = None
) -> bytes:
    """Read at most ``MAX_PROVIDER_ERROR_BODY_BYTES`` of a provider error body.

    The limit is enforced while consuming chunks, independent of Content-Length.
    Declared oversized bodies are not consumed at all, and any body that reaches
    or crosses the cap is closed/aborted without reading the remainder.
    """
    if _provider_error_body_too_large(response):
        await _close_provider_error_response(response)
        return b""
    chunks: list[bytes] = []
    total = 0
    iterator = response.aiter_bytes()
    try:
        while total < MAX_PROVIDER_ERROR_BODY_BYTES:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _StreamDeadlineExceeded
                try:
                    chunk = await asyncio.wait_for(iterator.__anext__(), timeout=remaining)
                except StopAsyncIteration:
                    break
                except (asyncio.TimeoutError, TimeoutError):
                    raise _StreamDeadlineExceeded from None
            else:
                try:
                    chunk = await iterator.__anext__()
                except StopAsyncIteration:
                    break
            if not chunk:
                continue
            remaining_bytes = MAX_PROVIDER_ERROR_BODY_BYTES - total
            if len(chunk) > remaining_bytes:
                chunks.append(chunk[:remaining_bytes])
                total += remaining_bytes
                break
            chunks.append(chunk)
            total += len(chunk)
    finally:
        await _close_provider_error_response(response)
    return b"".join(chunks)


def _safe_provider_diagnostic(
    response: httpx.Response, body_bytes: bytes | None = None
) -> tuple[str | None, str]:
    """Extract a bounded code and fixed safe message, never raw provider text."""
    try:
        raw = response.content if body_bytes is None else body_bytes
        body = json.loads(raw.decode("utf-8")) if raw else None
        error = body.get("error") if isinstance(body, dict) else None
        raw_code = error.get("code") if isinstance(error, dict) else None
    except Exception:
        # The error body may be unread, truncated at the byte cap, or malformed.
        raw_code = None
    code = None
    if isinstance(raw_code, (str, int)) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(raw_code)):
        code = str(raw_code)
    message = (
        "The AI provider rejected the request. Check the server-side model request configuration."
    )
    return code, message


class _StreamDeadlineExceeded(RuntimeError):
    """Internal signal: the overall streaming deadline elapsed."""


def _stream_deadline_error() -> ModelUnavailableError:
    return ModelUnavailableError(
        "The language model stream exceeded its overall deadline.",
        retryable=False,
    )


async def _bounded_line_iterator(aiter: AsyncIterator[str], deadline: float):
    """Yield lines from ``aiter`` without ever waiting past ``deadline``.

    An HTTPX read timeout only bounds a single read; a slowly trickling
    stream can keep producing chunks forever. This bounds the total
    consumption time of the stream.
    """
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _StreamDeadlineExceeded
        try:
            line = await asyncio.wait_for(aiter.__anext__(), timeout=remaining)
        except StopAsyncIteration:
            return
        except (asyncio.TimeoutError, TimeoutError):
            raise _StreamDeadlineExceeded from None
        yield line


@dataclass(frozen=True)
class ModelToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ModelTurn:
    content: str | None = None
    tool_calls: list[AgentToolCall] = field(default_factory=list)
    finish_reason: str | None = None


@dataclass(frozen=True)
class ModelStreamEvent:
    delta: str | None = None
    turn: ModelTurn | None = None
    provider_activity: bool = False


class ChatModel(Protocol):
    provider_name: str
    model_name: str

    async def generate(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
    ) -> ModelTurn: ...


ScriptResponder = Callable[
    [list[AgentMessage], list[ModelToolSpec]],
    ModelTurn | Awaitable[ModelTurn],
]


class ScriptedModel:
    """Deterministic offline model used by tests and mock evaluation."""

    def __init__(
        self,
        turns: Sequence[ModelTurn] | None = None,
        *,
        responder: ScriptResponder | None = None,
        default_content: str = "I couldn't complete that request.",
        provider_name: str = "scripted",
        model_name: str = "deterministic-mock",
        stream_chunks: Sequence[str] | None = None,
    ):
        self._turns = list(turns or [])
        self._responder = responder
        self._index = 0
        self.default_content = default_content
        self.provider_name = provider_name
        self.model_name = model_name
        self._stream_chunks = list(stream_chunks or [])
        self.calls: list[dict[str, Any]] = []

    async def generate(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
    ) -> ModelTurn:
        self.calls.append(
            {
                "messages": [message.model_dump() for message in messages],
                "tools": [spec.name for spec in tools],
            }
        )
        if self._responder is not None:
            result = self._responder(messages, tools)
            if inspect.isawaitable(result):
                result = await result
            return result
        if self._index < len(self._turns):
            turn = self._turns[self._index]
            self._index += 1
            return turn
        return ModelTurn(content=self.default_content)

    async def generate_stream(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
    ) -> AsyncIterator[ModelStreamEvent]:
        turn = await self.generate(messages=messages, tools=tools)
        if turn.content:
            for chunk in self._stream_chunks or [turn.content]:
                yield ModelStreamEvent(delta=chunk)
        yield ModelStreamEvent(turn=turn)


def _openai_messages(messages: list[AgentMessage]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            serialized_calls: list[dict[str, Any]] = []
            for call in message.tool_calls:
                serialized_call: dict[str, Any] = {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(
                            call.arguments,
                            sort_keys=True,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    },
                }
                signature = (call.provider_metadata or {}).get("google_thought_signature")
                if signature is not None:
                    serialized_call["extra_content"] = {"google": {"thought_signature": signature}}
                serialized_calls.append(serialized_call)
            serialized.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": serialized_calls,
                }
            )
        elif message.role == "tool":
            payload: dict[str, Any] = {
                "role": "tool",
                "tool_call_id": message.tool_call_id or "",
                "content": message.content,
            }
            if message.name:
                payload["name"] = message.name
            serialized.append(payload)
        else:
            serialized.append({"role": message.role, "content": message.content})
    return serialized


def _parse_tool_calls(raw_calls: Any) -> list[AgentToolCall]:
    if raw_calls is None:
        return []
    if not isinstance(raw_calls, list):
        raise ModelToolCallError("The language model returned invalid tool calls.")
    parsed: list[AgentToolCall] = []
    for index, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            raise ModelToolCallError("The language model returned invalid tool calls.")
        function = item.get("function")
        if not isinstance(function, dict):
            raise ModelToolCallError("The language model returned invalid tool calls.")
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ModelToolCallError("The language model returned invalid tool calls.")
        raw_arguments = function.get("arguments")
        if isinstance(raw_arguments, dict):
            arguments = raw_arguments
        elif isinstance(raw_arguments, str):
            if not raw_arguments.strip():
                arguments = {}
            else:
                try:
                    arguments = json.loads(raw_arguments)
                except (TypeError, ValueError):
                    raise ModelToolCallError(
                        "The language model returned invalid tool arguments."
                    ) from None
                if not isinstance(arguments, dict):
                    raise ModelToolCallError("The language model returned invalid tool arguments.")
        else:
            raise ModelToolCallError("The language model returned invalid tool arguments.")
        call_id = item.get("id")
        if not isinstance(call_id, str) or not call_id.strip():
            call_id = f"call_{index}"
        parsed.append(
            AgentToolCall(
                id=call_id,
                name=name.strip(),
                arguments=arguments,
                provider_metadata=_parse_provider_metadata(item.get("extra_content")),
            )
        )
    return parsed


def _parse_provider_metadata(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ModelToolCallError()
    google = raw.get("google")
    if google is None:
        return None
    if not isinstance(google, dict):
        raise ModelToolCallError()
    signature = google.get("thought_signature")
    if signature is None:
        return None
    if not isinstance(signature, str) or not signature:
        raise ModelToolCallError()
    return {"google_thought_signature": signature}


class OpenAICompatibleModel:
    """Generic OpenAI-compatible chat-completions adapter over plain HTTP."""

    provider_name = "openai_compatible"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        parsed = urlparse(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or any(char in base_url for char in ("?", "#"))
        ):
            raise ModelConfigurationError("The configured model base URL is invalid.")
        if not isinstance(api_key, str) or not api_key.strip():
            raise ModelConfigurationError("The configured model API key is missing.")
        if not isinstance(model_name, str) or not model_name.strip():
            raise ModelConfigurationError("The configured model name is missing.")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._model_name = model_name.strip()
        self._timeout = float(timeout_seconds)
        self._transport = transport
        self.model_name = self._model_name

    async def generate(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
    ) -> ModelTurn:
        body: dict[str, Any] = {
            "model": self._model_name,
            "messages": _openai_messages(messages),
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.input_schema,
                    },
                }
                for spec in tools
            ]
            body["tool_choice"] = "auto"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        retry_started_at: float | None = None
        data: Any = None
        for attempt in range(1, MAX_PROVIDER_ATTEMPTS + 1):
            timeout = self._retry_request_timeout(retry_started_at)
            try:
                async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                    response = await client.post(
                        f"{self._base_url}/chat/completions", headers=headers, json=body
                    )
                    _check_provider_response(response)
                    data = response.json()
                break
            except (ModelUnavailableError, ModelRateLimitError) as exc:
                if not exc.retryable:
                    raise
                retry, retry_started_at = await _wait_for_provider_retry(
                    attempt, retry_started_at, exc.retry_after_seconds
                )
                if retry:
                    continue
                raise
            except httpx.TimeoutException:
                exc = ModelUnavailableError(
                    "The language model provider timed out.", retryable=True
                )
                retry, retry_started_at = await _wait_for_provider_retry(
                    attempt, retry_started_at, None
                )
                if retry:
                    continue
                raise exc from None
            except httpx.HTTPError:
                exc = ModelUnavailableError(retryable=True)
                retry, retry_started_at = await _wait_for_provider_retry(
                    attempt, retry_started_at, None
                )
                if retry:
                    continue
                raise exc from None
            except ValueError:
                raise ModelResponseError() from None
        try:
            message = data["choices"][0]["message"]
            content = message.get("content")
            if content is not None and not isinstance(content, str):
                raise ModelResponseError()
            tool_calls = _parse_tool_calls(message.get("tool_calls"))
        except ModelError:
            raise
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelResponseError() from None
        return ModelTurn(
            content=content or "",
            tool_calls=tool_calls,
            finish_reason=data["choices"][0].get("finish_reason"),
        )

    def _retry_request_timeout(self, retry_started_at: float | None) -> float:
        if retry_started_at is None:
            return self._timeout
        remaining = MAX_PROVIDER_RETRY_SECONDS - (time.monotonic() - retry_started_at)
        if remaining <= 0:
            return 0.0
        return min(self._timeout, remaining)

    async def generate_stream(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
    ) -> AsyncIterator[ModelStreamEvent]:
        # Strict overall deadline for the full retry sequence: an HTTPX
        # read timeout never bounds a slowly trickling stream.
        overall_deadline = time.monotonic() + MAX_STREAM_TOTAL_SECONDS
        retry_started_at: float | None = None
        retry_error: ModelError | None = None
        for attempt in range(1, MAX_PROVIDER_ATTEMPTS + 1):
            response_started = False
            try:
                timeout = self._retry_request_timeout(retry_started_at)
                if timeout <= 0:
                    raise retry_error or ModelUnavailableError(retryable=True)
                remaining = overall_deadline - time.monotonic()
                if remaining <= 0:
                    raise retry_error or ModelUnavailableError(retryable=True)
                if timeout > remaining:
                    timeout = remaining
                attempt_deadline = min(overall_deadline, time.monotonic() + max(timeout, 0.001))
                try:
                    async for item in self._generate_stream_once(
                        messages=messages,
                        tools=tools,
                        timeout_seconds=timeout,
                        deadline=attempt_deadline,
                    ):
                        if item.delta or item.provider_activity:
                            response_started = True
                        yield item
                    return
                except _StreamDeadlineExceeded:
                    raise _stream_deadline_error() from None
            except (ModelUnavailableError, ModelRateLimitError) as exc:
                if response_started or not exc.retryable:
                    raise
                retry_error = exc
                retry, retry_started_at = await _wait_for_provider_retry(
                    attempt, retry_started_at, exc.retry_after_seconds
                )
                if not retry:
                    raise

    async def _generate_stream_once(
        self,
        *,
        messages: list[AgentMessage],
        tools: list[ModelToolSpec],
        timeout_seconds: float,
        deadline: float | None = None,
    ) -> AsyncIterator[ModelStreamEvent]:
        body: dict[str, Any] = {
            "model": self._model_name,
            "messages": _openai_messages(messages),
            "stream": True,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.input_schema,
                    },
                }
                for spec in tools
            ]
            body["tool_choice"] = "auto"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        text_parts: list[str] = []
        text_size = 0
        call_parts: dict[int, dict[str, Any]] = {}
        indexed_calls: dict[int, int] = {}
        call_external_indices: dict[int, int | None] = {}
        identified_calls: dict[str, int] = {}
        next_internal_index = 0
        finish_reason: str | None = None
        saw_done = False

        def create_call(call_id: str | None, external_index: int | None = None) -> int:
            nonlocal next_internal_index
            internal_index = next_internal_index
            next_internal_index += 1
            call_parts[internal_index] = {
                "id": call_id or "",
                "name": "",
                "arguments": "",
                "signature": None,
            }
            call_external_indices[internal_index] = external_index
            if call_id:
                identified_calls[call_id] = internal_index
            return internal_index

        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds, transport=self._transport
            ) as client:
                async with client.stream(
                    "POST", f"{self._base_url}/chat/completions", headers=headers, json=body
                ) as response:
                    error_body: bytes | None = None
                    if not response.is_success:
                        error_body = await _read_bounded_provider_error_body(
                            response, deadline=deadline
                        )
                    _check_provider_response(response, error_body=error_body)
                    line_source = (
                        _bounded_line_iterator(response.aiter_lines(), deadline)
                        if deadline is not None
                        else response.aiter_lines()
                    )
                    async for line in line_source:
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            saw_done = True
                            break
                        try:
                            chunk = json.loads(payload)
                            choice = chunk["choices"][0]
                            delta = choice.get("delta", {})
                            if not isinstance(delta, dict):
                                raise TypeError
                            chunk_finish_reason = choice.get("finish_reason")
                            if chunk_finish_reason is not None and not isinstance(
                                chunk_finish_reason, str
                            ):
                                raise TypeError
                        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                            raise ModelResponseError() from None
                        if chunk_finish_reason is not None:
                            finish_reason = chunk_finish_reason
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            remaining = MAX_STREAM_RESPONSE_CHARS - text_size
                            if remaining <= 0:
                                continue
                            text = text[:remaining]
                            text_parts.append(text)
                            text_size += len(text)
                            yield ModelStreamEvent(delta=text)
                        streamed_calls = delta.get("tool_calls", []) or []
                        if not isinstance(streamed_calls, list):
                            raise ModelToolCallError()
                        if streamed_calls:
                            yield ModelStreamEvent(provider_activity=True)
                        for call in streamed_calls:
                            if not isinstance(call, dict):
                                raise ModelToolCallError()
                            raw_index = call.get("index")
                            if raw_index is not None and (
                                type(raw_index) is not int or raw_index < 0
                            ):
                                raise ModelToolCallError()
                            raw_call_id = call.get("id")
                            if raw_call_id is not None and not isinstance(raw_call_id, str):
                                raise ModelToolCallError()
                            call_id = raw_call_id.strip() if isinstance(raw_call_id, str) else ""
                            if raw_call_id is not None and not call_id:
                                raise ModelToolCallError()

                            if raw_index is not None:
                                internal_index = indexed_calls.get(raw_index)
                                identified_index = (
                                    identified_calls.get(call_id) if call_id else None
                                )
                                if (
                                    internal_index is not None
                                    and identified_index is not None
                                    and internal_index != identified_index
                                ):
                                    raise ModelToolCallError()
                                if internal_index is None:
                                    internal_index = identified_index
                                    if (
                                        internal_index is not None
                                        and call_external_indices[internal_index] is not None
                                        and call_external_indices[internal_index] != raw_index
                                    ):
                                        raise ModelToolCallError()
                                    if internal_index is None:
                                        internal_index = create_call(call_id or None, raw_index)
                                    else:
                                        call_external_indices[internal_index] = raw_index
                                    indexed_calls[raw_index] = internal_index
                            elif call_id:
                                internal_index = identified_calls.get(call_id)
                                if internal_index is None:
                                    internal_index = create_call(call_id)
                            else:
                                # Without an index or stable ID there is no safe way to
                                # distinguish a new call from another call's fragment.
                                raise ModelToolCallError()

                            part = call_parts[internal_index]
                            if call_id:
                                if part["id"] and part["id"] != call_id:
                                    raise ModelToolCallError()
                                part["id"] = call_id
                                mapped_index = identified_calls.get(call_id)
                                if mapped_index is not None and mapped_index != internal_index:
                                    raise ModelToolCallError()
                                identified_calls[call_id] = internal_index
                            metadata = _parse_provider_metadata(call.get("extra_content"))
                            signature = (metadata or {}).get("google_thought_signature")
                            if signature is not None:
                                if part["signature"] not in (None, signature):
                                    raise ModelToolCallError()
                                part["signature"] = signature
                            function = call.get("function", {})
                            if not isinstance(function, dict):
                                raise ModelToolCallError()
                            for key in ("name", "arguments"):
                                if isinstance(function.get(key), str):
                                    part[key] += function[key]
                                    if len(part[key]) > MAX_STREAM_RESPONSE_CHARS:
                                        raise ModelToolCallError()
                                elif function.get(key) is not None:
                                    raise ModelToolCallError()
        except httpx.TimeoutException:
            raise ModelUnavailableError(
                "The language model provider timed out.", retryable=True
            ) from None
        except httpx.HTTPError:
            raise ModelUnavailableError(retryable=True) from None
        except ValueError:
            raise ModelResponseError() from None
        if not saw_done:
            raise ModelUnavailableError(
                "The language model stream ended before completion.", retryable=True
            )
        internal_order = list(call_parts)
        if call_parts and len(indexed_calls) == len(call_parts):
            internal_order = [internal for _external, internal in sorted(indexed_calls.items())]
        calls = _parse_tool_calls(
            [
                {
                    "id": item["id"],
                    "function": {"name": item["name"], "arguments": item["arguments"]},
                    **(
                        {"extra_content": {"google": {"thought_signature": item["signature"]}}}
                        if item["signature"] is not None
                        else {}
                    ),
                }
                for internal in internal_order
                for item in [call_parts[internal]]
            ]
        )
        yield ModelStreamEvent(
            turn=ModelTurn(
                content="".join(text_parts) or "",
                tool_calls=calls,
                finish_reason="tool_calls" if calls else finish_reason,
            )
        )


def get_model_provider(config=None) -> ChatModel:
    """Build the configured provider or fail clearly without making paid calls."""
    cfg = config
    if cfg is None:
        from backend.app.core.config import settings as cfg
    provider = (cfg.genie_llm_provider or "").strip().casefold()
    if provider in {"", "unconfigured", "none"}:
        raise ModelNotConfiguredError()
    if provider in {"fake", "mock", "scripted"}:
        if cfg.is_deployed:
            raise ModelConfigurationError(
                "The deterministic mock model is not allowed in a deployed environment."
            )
        return ScriptedModel(
            provider_name="scripted",
            model_name=(cfg.genie_llm_model or "deterministic-mock").strip(),
        )
    if provider in {"openai_compatible", "openai-compatible"}:
        model_name = (cfg.genie_llm_model or "").strip()
        api_key = (cfg.genie_llm_api_key or "").strip()
        base_url = (cfg.genie_llm_base_url or "").strip()
        if not model_name or not api_key or not base_url:
            raise ModelConfigurationError(
                "GENIE_LLM_MODEL, GENIE_LLM_API_KEY and GENIE_LLM_BASE_URL are required "
                "for the openai_compatible provider."
            )
        return OpenAICompatibleModel(
            base_url=base_url,
            api_key=api_key,
            model_name=model_name,
            timeout_seconds=cfg.genie_llm_timeout_seconds,
        )
    raise ModelConfigurationError("The configured language model provider is not supported.")


__all__ = [
    "ChatModel",
    "ModelAuthenticationError",
    "ModelConfigurationError",
    "ModelError",
    "ModelNotConfiguredError",
    "ModelRateLimitError",
    "ModelRequestRejectedError",
    "ModelResponseError",
    "ModelToolCallError",
    "ModelToolSpec",
    "ModelStreamEvent",
    "ModelTurn",
    "ModelUnavailableError",
    "OpenAICompatibleModel",
    "ScriptedModel",
    "get_model_provider",
]
