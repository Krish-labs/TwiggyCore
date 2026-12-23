"""Provider-independent language model abstraction for the Genie agent.

No vendor SDK is hard-coded. The default provider is ``unconfigured`` and fails
clearly; tests use the deterministic in-process ``ScriptedModel``. A generic
OpenAI-compatible HTTP adapter is available when explicitly configured through
environment settings (``GENIE_LLM_PROVIDER=openai_compatible``, ``GENIE_LLM_MODEL``,
``GENIE_LLM_API_KEY``, ``GENIE_LLM_BASE_URL``). Live provider calls are never made
implicitly and no provider cost assumptions are encoded.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from backend.app.agents.state import AgentMessage, AgentToolCall

MAX_STREAM_RESPONSE_CHARS = 32_000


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


class ModelConfigurationError(ModelError):
    code = "MODEL_CONFIGURATION_INVALID"
    safe_message = "The language model provider is not configured correctly."


class ModelResponseError(ModelError):
    code = "INVALID_MODEL_RESPONSE"
    safe_message = "The language model returned an invalid response."


class ModelToolCallError(ModelResponseError):
    code = "INVALID_MODEL_TOOL_CALL"
    safe_message = "The language model returned invalid tool-call arguments."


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
            serialized.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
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
                        for call in message.tool_calls
                    ],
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
        parsed.append(AgentToolCall(id=call_id, name=name.strip(), arguments=arguments))
    return parsed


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
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions", headers=headers, json=body
                )
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException:
            raise ModelUnavailableError("The language model provider timed out.") from None
        except httpx.HTTPError:
            raise ModelUnavailableError() from None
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

    async def generate_stream(
        self, *, messages: list[AgentMessage], tools: list[ModelToolSpec]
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
        call_parts: dict[int, dict[str, str]] = {}
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                async with client.stream(
                    "POST", f"{self._base_url}/chat/completions", headers=headers, json=body
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload)
                            delta = chunk["choices"][0].get("delta", {})
                        except (ValueError, KeyError, IndexError, TypeError):
                            raise ModelResponseError() from None
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            remaining = MAX_STREAM_RESPONSE_CHARS - text_size
                            if remaining <= 0:
                                continue
                            text = text[:remaining]
                            text_parts.append(text)
                            text_size += len(text)
                            yield ModelStreamEvent(delta=text)
                        for call in delta.get("tool_calls", []) or []:
                            index = call.get("index")
                            if not isinstance(index, int):
                                raise ModelToolCallError()
                            part = call_parts.setdefault(
                                index, {"id": "", "name": "", "arguments": ""}
                            )
                            if isinstance(call.get("id"), str):
                                part["id"] += call["id"]
                            function = call.get("function") or {}
                            for key in ("name", "arguments"):
                                if isinstance(function.get(key), str):
                                    part[key] += function[key]
                                    if len(part[key]) > MAX_STREAM_RESPONSE_CHARS:
                                        raise ModelToolCallError()
        except httpx.TimeoutException:
            raise ModelUnavailableError("The language model provider timed out.") from None
        except httpx.HTTPError:
            raise ModelUnavailableError() from None
        except ValueError:
            raise ModelResponseError() from None
        calls = _parse_tool_calls(
            [
                {
                    "id": item["id"],
                    "function": {"name": item["name"], "arguments": item["arguments"]},
                }
                for _index, item in sorted(call_parts.items())
            ]
        )
        yield ModelStreamEvent(turn=ModelTurn(content="".join(text_parts) or "", tool_calls=calls))


def get_model_provider(config=None) -> ChatModel:
    """Build the configured provider or fail clearly without making paid calls."""
    cfg = config
    if cfg is None:
        from backend.app.core.config import settings as cfg
    provider = (cfg.genie_llm_provider or "").strip().casefold()
    if provider in {"", "unconfigured", "none"}:
        raise ModelUnavailableError("No language model provider is configured.")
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
    "ModelConfigurationError",
    "ModelError",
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
