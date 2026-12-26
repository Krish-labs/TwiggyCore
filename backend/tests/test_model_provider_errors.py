import asyncio
from types import SimpleNamespace

import httpx
import pytest

from backend.app.agents.providers import (
    ModelAuthenticationError,
    ModelConfigurationError,
    ModelNotConfiguredError,
    ModelRateLimitError,
    ModelRequestRejectedError,
    ModelUnavailableError,
    OpenAICompatibleModel,
    get_model_provider,
)


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (401, ModelAuthenticationError),
        (403, ModelAuthenticationError),
        (429, ModelRateLimitError),
        (400, ModelRequestRejectedError),
        (404, ModelConfigurationError),
        (503, ModelUnavailableError),
    ],
)
@pytest.mark.parametrize("streaming", [False, True])
def test_provider_http_failures_are_distinguished_and_sanitized(status_code, error_type, streaming):
    def respond(_request):
        return httpx.Response(status_code, text="private provider response and credential detail")

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="secret-provider-key",
        model_name="model-test",
        transport=httpx.MockTransport(respond),
    )

    async def invoke():
        if not streaming:
            await model.generate(messages=[], tools=[])
            return
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(error_type) as raised:
        asyncio.run(invoke())
    assert "secret-provider-key" not in raised.value.safe_message
    assert "private provider response" not in raised.value.safe_message


def test_unconfigured_provider_has_its_own_actionable_error_without_a_call():
    config = SimpleNamespace(genie_llm_provider="unconfigured")

    with pytest.raises(ModelNotConfiguredError) as raised:
        get_model_provider(config)

    assert raised.value.code == "MODEL_PROVIDER_NOT_CONFIGURED"
    assert "GENIE_LLM_PROVIDER" in raised.value.safe_message
    assert "GENIE_LLM_API_KEY" in raised.value.safe_message


def test_http_400_keeps_only_safe_provider_code_not_raw_error_message():
    secret = "signature-secret-tool-argument-api-key"

    def respond(_request):
        return httpx.Response(
            400,
            json={"error": {"code": "INVALID_ARGUMENT", "message": secret}},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelRequestRejectedError) as raised:
        asyncio.run(model.generate(messages=[], tools=[]))
    assert raised.value.provider_code == "INVALID_ARGUMENT"
    assert raised.value.provider_message == (
        "The AI provider rejected the request. Check the server-side model request configuration."
    )
    assert secret not in str(raised.value)
    assert secret not in raised.value.provider_message


def _successful_json_response():
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": "recovered"}, "finish_reason": "stop"}]},
    )


def test_http_503_retries_then_recovers_and_honors_retry_after(monkeypatch):
    calls = 0
    delays = []

    async def no_wait(delay):
        delays.append(delay)

    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", no_wait)
    monkeypatch.setattr("backend.app.agents.providers.random.uniform", lambda low, high: low)

    def respond(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, headers={"Retry-After": "0.4"})
        return _successful_json_response()

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    turn = asyncio.run(model.generate(messages=[], tools=[]))
    assert turn.content == "recovered"
    assert calls == 2
    assert delays == [0.4]


def test_http_503_exhausts_bounded_attempts(monkeypatch):
    calls = 0

    async def no_wait(_delay):
        return None

    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", no_wait)
    monkeypatch.setattr("backend.app.agents.providers.random.uniform", lambda low, high: 0)

    def respond(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(503, headers={"Retry-After": "0"})

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelUnavailableError):
        asyncio.run(model.generate(messages=[], tools=[]))
    assert calls == 3


def test_retry_after_beyond_retry_window_is_not_shortened_or_retried(monkeypatch):
    calls = 0
    delays = []

    async def no_wait(delay):
        delays.append(delay)

    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", no_wait)

    def respond(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(503, headers={"Retry-After": "30"})

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelUnavailableError):
        asyncio.run(model.generate(messages=[], tools=[]))
    assert calls == 1
    assert delays == []


def test_http_400_and_authentication_failures_are_not_retried():
    for status_code, error_type in [
        (400, ModelRequestRejectedError),
        (401, ModelAuthenticationError),
    ]:
        calls = 0

        def respond(_request):
            nonlocal calls
            calls += 1
            return httpx.Response(status_code, json={"error": {"code": "bad"}})

        model = OpenAICompatibleModel(
            base_url="https://provider.test/v1",
            api_key="test-key",
            model_name="test-model",
            transport=httpx.MockTransport(respond),
        )
        with pytest.raises(error_type):
            asyncio.run(model.generate(messages=[], tools=[]))
        assert calls == 1


def test_retry_after_http_date_and_total_retry_window_are_bounded(monkeypatch):
    from datetime import UTC, datetime

    from backend.app.agents.providers import _parse_retry_after, _wait_for_provider_retry

    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    assert _parse_retry_after("Wed, 23 Dec 2026 12:00:02 GMT", now=now) == 2

    clock = [0.0]
    delays = []

    def monotonic():
        return clock[0]

    async def sleep(delay):
        delays.append(delay)
        clock[0] += delay

    monkeypatch.setattr("backend.app.agents.providers.time.monotonic", monotonic)
    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", sleep)
    first, started = asyncio.run(_wait_for_provider_retry(1, None, 2.0))
    second, started = asyncio.run(_wait_for_provider_retry(2, started, 2.0))
    assert first is True
    assert second is False
    assert delays == [2.0]


def test_http_503_without_transient_hint_is_not_retried():
    calls = 0

    def respond(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={"error": {"code": "SERVICE_DISABLED"}})

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelUnavailableError):
        asyncio.run(model.generate(messages=[], tools=[]))
    assert calls == 1


class _UnreadErrorBody(httpx.AsyncByteStream):
    def __init__(self, body: bytes):
        self.body = body
        self.consumed = False

    async def __aiter__(self):
        self.consumed = True
        yield self.body

    async def aclose(self):
        return None


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (400, ModelRequestRejectedError),
        (401, ModelAuthenticationError),
        (403, ModelAuthenticationError),
        (429, ModelRateLimitError),
        (503, ModelUnavailableError),
    ],
)
def test_streamed_http_errors_read_unbuffered_body_before_safe_classification(
    status_code, error_type
):
    stream = _UnreadErrorBody(
        b'{"error":{"code":"OVERLOADED","message":"private body api-key-secret"}}'
    )

    def respond(_request):
        return httpx.Response(status_code, stream=stream)

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="private-header-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )

    async def invoke():
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(error_type) as raised:
        asyncio.run(invoke())
    assert stream.consumed is True
    assert "private body api-key-secret" not in str(raised.value)
    assert "private-header-key" not in str(raised.value)
    assert "private body api-key-secret" not in raised.value.safe_message


class _OversizedErrorBody(httpx.AsyncByteStream):
    def __init__(self, *, chunk_size: int = 1024, chunks: int = 64, delay: float = 0.0):
        self.chunk_size = chunk_size
        self.chunk_count = chunks
        self.delay = delay
        self.yielded_bytes = 0
        self.yielded_chunks = 0
        self.closed = False

    async def __aiter__(self):
        for _ in range(self.chunk_count):
            if self.delay:
                await asyncio.sleep(self.delay)
            self.yielded_chunks += 1
            self.yielded_bytes += self.chunk_size
            yield b"x" * self.chunk_size

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("declared_length", [None, "10"])
def test_chunked_oversized_error_body_is_byte_bounded_and_closed(declared_length):
    from backend.app.agents.providers import MAX_PROVIDER_ERROR_BODY_BYTES

    stream = _OversizedErrorBody(chunk_size=1024, chunks=64)
    headers = {} if declared_length is None else {"content-length": declared_length}

    def respond(_request):
        return httpx.Response(400, stream=stream, headers=headers)

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="private-header-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )

    async def invoke():
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(ModelRequestRejectedError) as raised:
        asyncio.run(invoke())
    assert stream.closed is True
    assert stream.yielded_bytes <= MAX_PROVIDER_ERROR_BODY_BYTES
    assert stream.yielded_chunks <= MAX_PROVIDER_ERROR_BODY_BYTES // 1024
    assert raised.value.provider_code is None
    assert "private oversized provider diagnostic" not in str(raised.value)
    assert "private-header-key" not in str(raised.value)


def test_declared_oversized_error_body_is_not_consumed_and_is_closed():
    from backend.app.agents.providers import (
        MAX_PROVIDER_ERROR_BODY_BYTES,
        ModelAuthenticationError,
    )

    stream = _OversizedErrorBody()
    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="private-header-key",
        model_name="test-model",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                401,
                headers={"content-length": str(MAX_PROVIDER_ERROR_BODY_BYTES + 1)},
                stream=stream,
            )
        ),
    )

    async def invoke():
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(ModelAuthenticationError) as raised:
        asyncio.run(invoke())
    assert stream.yielded_chunks == 0
    assert stream.closed is True
    assert "private-header-key" not in str(raised.value)


def test_slow_error_body_preserves_stream_deadline(monkeypatch):
    from backend.app.agents import providers as providers_module
    from backend.app.agents.providers import ModelUnavailableError

    monkeypatch.setattr(providers_module, "MAX_STREAM_TOTAL_SECONDS", 0.15)
    stream = _OversizedErrorBody(chunk_size=100, chunks=5, delay=1.0)
    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="private-header-key",
        model_name="test-model",
        transport=httpx.MockTransport(lambda _request: httpx.Response(503, stream=stream)),
    )

    async def invoke():
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(ModelUnavailableError, match="overall deadline"):
        asyncio.run(invoke())
    assert stream.closed is True
    assert stream.yielded_chunks == 0


def test_streamed_malformed_error_body_keeps_safe_400_classification():
    stream = _UnreadErrorBody(b"not-json private provider diagnostic")
    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="private-header-key",
        model_name="test-model",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                400, stream=stream, headers={"content-type": "text/plain"}
            )
        ),
    )

    async def invoke():
        async for _event in model.generate_stream(messages=[], tools=[]):
            pass

    with pytest.raises(ModelRequestRejectedError) as raised:
        asyncio.run(invoke())
    assert stream.consumed is True
    assert raised.value.provider_code is None
    assert "private provider diagnostic" not in str(raised.value)
    assert "private-header-key" not in str(raised.value)
