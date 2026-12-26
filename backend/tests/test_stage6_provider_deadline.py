"""Regression tests for the strict streaming deadline."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import backend.app.agents.providers as providers_module
from backend.app.agents.providers import ModelUnavailableError, OpenAICompatibleModel


class _AsyncByteStream(httpx.AsyncByteStream):
    def __init__(self, agen):
        self._agen = agen

    async def __aiter__(self):
        async for chunk in self._agen:
            yield chunk


class SlowStreamTransport(httpx.AsyncBaseTransport):
    def __init__(self, *, delay: float, count: int):
        self.delay = delay
        self.count = count
        self.requests = 0

    async def handle_async_request(self, request):
        self.requests += 1

        async def gen():
            for _ in range(self.count):
                await asyncio.sleep(self.delay)
                payload = {"choices": [{"delta": {"content": "x"}, "finish_reason": None}]}
                yield f"data: {json.dumps(payload)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_AsyncByteStream(gen())
        )


def test_stream_deadline_bounds_a_slowly_trickling_chunk_stream(monkeypatch):
    monkeypatch.setattr(providers_module, "MAX_STREAM_TOTAL_SECONDS", 0.5)
    transport = SlowStreamTransport(delay=0.2, count=10)
    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=transport,
    )
    received = []

    async def collect():
        async for item in model.generate_stream(messages=[], tools=[]):
            if item.delta:
                received.append(item.delta)

    with pytest.raises(ModelUnavailableError, match="overall deadline"):
        asyncio.run(collect())
    # Chunks that arrived before the deadline were delivered, but the
    # deadline stopped the stream and no retry was started.
    assert 0 < len(received) < 10
    assert transport.requests == 1


def test_fast_stream_still_completes_after_the_deadline_change(monkeypatch):
    monkeypatch.setattr(providers_module, "MAX_STREAM_TOTAL_SECONDS", 30.0)
    transport = SlowStreamTransport(delay=0.01, count=3)
    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=transport,
    )
    received = []

    async def collect():
        async for item in model.generate_stream(messages=[], tools=[]):
            if item.delta:
                received.append(item.delta)

    asyncio.run(collect())
    assert len(received) == 3
    assert transport.requests == 1
