import asyncio
import json

import httpx
import pytest

from backend.app.agents.providers import (
    ModelToolCallError,
    ModelToolSpec,
    ModelUnavailableError,
    OpenAICompatibleModel,
)


def _stream_model(chunks):
    payload = (
        "".join(f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n" for chunk in chunks)
        + "data: [DONE]\n\n"
    )

    def respond(_request):
        return httpx.Response(
            200,
            content=payload,
            headers={"content-type": "text/event-stream"},
        )

    return OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key-not-real",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )


def _chunk(*, delta=None, finish_reason=None):
    return {"choices": [{"delta": delta or {}, "finish_reason": finish_reason}]}


def _call(*, index=None, call_id=None, name=None, arguments=None):
    result = {}
    if index is not None:
        result["index"] = index
    if call_id is not None:
        result["id"] = call_id
    function = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    result["function"] = function
    return result


async def _collect(model):
    events = [
        event
        async for event in model.generate_stream(
            messages=[],
            tools=[ModelToolSpec(name="search_restaurants", description="", input_schema={})],
        )
    ]
    return events[-1].turn


def test_openai_indexed_call_assembles_fragments_and_keeps_first_id_only():
    model = _stream_model(
        [
            _chunk(delta={"tool_calls": [_call(index=0, call_id="call_1", name="search_")]}),
            _chunk(
                delta={"tool_calls": [_call(index=0, name="restaurants", arguments='{"city":')]}
            ),
            _chunk(
                delta={"tool_calls": [_call(index=0, arguments='"Pune"}')]},
                finish_reason="tool_calls",
            ),
        ]
    )

    turn = asyncio.run(_collect(model))

    assert turn.finish_reason == "tool_calls"
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].id == "call_1"
    assert turn.tool_calls[0].name == "search_restaurants"
    assert turn.tool_calls[0].arguments == {"city": "Pune"}


def test_gemini_single_tool_call_without_index_is_accepted():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(
                            call_id="gemini_call_1",
                            name="view_cart",
                            arguments="{}",
                        )
                    ]
                },
                finish_reason="stop",
            )
        ]
    )

    turn = asyncio.run(_collect(model))

    assert turn.finish_reason == "tool_calls"
    assert [(call.id, call.name, call.arguments) for call in turn.tool_calls] == [
        ("gemini_call_1", "view_cart", {})
    ]


def test_unindexed_stable_id_associates_fragmented_arguments():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(call_id="stable", name="get_menu", arguments='{"restaurant_id":')
                    ]
                }
            ),
            _chunk(delta={"tool_calls": [_call(call_id="stable", arguments='"R1"}')]}),
            _chunk(finish_reason="stop"),
        ]
    )

    turn = asyncio.run(_collect(model))

    assert turn.finish_reason == "tool_calls"
    assert len(turn.tool_calls) == 1
    assert turn.tool_calls[0].id == "stable"
    assert turn.tool_calls[0].arguments == {"restaurant_id": "R1"}


def test_multiple_unindexed_calls_with_distinct_ids_stay_separate():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(call_id="call_a", name="view_cart", arguments="{}"),
                        _call(
                            call_id="call_b", name="search_restaurants", arguments='{"city":"Pune"}'
                        ),
                    ]
                },
                finish_reason="stop",
            )
        ]
    )

    turn = asyncio.run(_collect(model))

    assert [call.id for call in turn.tool_calls] == ["call_a", "call_b"]
    assert [call.name for call in turn.tool_calls] == ["view_cart", "search_restaurants"]
    assert [call.arguments for call in turn.tool_calls] == [{}, {"city": "Pune"}]
    assert turn.finish_reason == "tool_calls"


def test_unindexed_fragment_without_id_is_rejected_as_ambiguous():
    model = _stream_model(
        [
            _chunk(
                delta={"tool_calls": [_call(call_id="identified", name="get_menu", arguments="{")]}
            ),
            _chunk(delta={"tool_calls": [_call(arguments='"restaurant_id":"R1"}')]}),
        ]
    )

    with pytest.raises(ModelToolCallError):
        asyncio.run(_collect(model))


def test_reused_call_id_cannot_merge_distinct_openai_indices():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(index=0, call_id="duplicate", name="view_cart", arguments="{}"),
                        _call(index=1, call_id="duplicate", name="get_menu", arguments="{}"),
                    ]
                }
            )
        ]
    )

    with pytest.raises(ModelToolCallError):
        asyncio.run(_collect(model))


def test_terminal_stop_reason_is_normalized_when_calls_were_emitted():
    model = _stream_model(
        [
            _chunk(delta={"tool_calls": [_call(call_id="c1", name="view_cart", arguments="{}")]}),
            _chunk(finish_reason="stop"),
        ]
    )

    assert asyncio.run(_collect(model)).finish_reason == "tool_calls"


def test_standard_indexed_multiple_calls_remain_distinct_when_ids_are_first_chunk_only():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(index=1, call_id="second", name="get_menu", arguments="{"),
                        _call(index=0, call_id="first", name="view_cart", arguments="{"),
                    ]
                }
            ),
            _chunk(
                delta={
                    "tool_calls": [
                        _call(index=0, arguments='"include_items":true}'),
                        _call(index=1, arguments='"restaurant_id":"R2"}'),
                    ]
                },
                finish_reason="tool_calls",
            ),
        ]
    )

    turn = asyncio.run(_collect(model))

    assert [(call.id, call.name) for call in turn.tool_calls] == [
        ("first", "view_cart"),
        ("second", "get_menu"),
    ]
    assert turn.tool_calls[0].arguments == {"include_items": True}
    assert turn.tool_calls[1].arguments == {"restaurant_id": "R2"}


def test_malformed_streamed_tool_arguments_are_rejected():
    model = _stream_model(
        [
            _chunk(
                delta={
                    "tool_calls": [
                        _call(call_id="bad", name="get_menu", arguments='{"restaurant_id":')
                    ]
                },
                finish_reason="stop",
            )
        ]
    )

    with pytest.raises(ModelToolCallError):
        asyncio.run(_collect(model))


def test_terminal_finish_reason_is_preserved_when_no_tools_were_returned():
    model = _stream_model([_chunk(delta={"content": "Done"}), _chunk(finish_reason="stop")])

    turn = asyncio.run(_collect(model))

    assert turn.content == "Done"
    assert turn.tool_calls == []
    assert turn.finish_reason == "stop"


class _FailAfterChunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        raise httpx.ReadError("simulated stream disconnect")


async def _collect_events(model):
    events = []
    async for event in model.generate_stream(messages=[], tools=[]):
        events.append(event)
    return events


def test_stream_503_before_any_content_retries_and_recovers(monkeypatch):
    calls = 0

    async def no_wait(_delay):
        return None

    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", no_wait)
    monkeypatch.setattr("backend.app.agents.providers.random.uniform", lambda low, high: 0)

    def respond(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, headers={"Retry-After": "0"})
        payload = f"data: {json.dumps(_chunk(delta={'content': 'ok'}))}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=payload, headers={"content-type": "text/event-stream"})

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    events = asyncio.run(_collect_events(model))
    assert calls == 2
    assert events[-1].turn.content == "ok"


def test_stream_disconnect_after_partial_text_is_not_retried():
    calls = 0

    def respond(_request):
        nonlocal calls
        calls += 1
        chunk = f"data: {json.dumps(_chunk(delta={'content': 'partial'}))}\n\n".encode()
        return httpx.Response(
            200,
            stream=_FailAfterChunks([chunk]),
            headers={"content-type": "text/event-stream"},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )

    async def invoke():
        events = []
        with pytest.raises(ModelUnavailableError):
            async for event in model.generate_stream(messages=[], tools=[]):
                events.append(event)
        return events

    events = asyncio.run(invoke())
    assert calls == 1
    assert [event.delta for event in events] == ["partial"]


def test_stream_disconnect_after_tool_call_fragment_is_not_retried():
    calls = 0

    def respond(_request):
        nonlocal calls
        calls += 1
        call = _call(index=0, call_id="c1", name="add_to_cart", arguments="{}")
        chunk = f"data: {json.dumps(_chunk(delta={'tool_calls': [call]}))}\n\n".encode()
        return httpx.Response(
            200,
            stream=_FailAfterChunks([chunk]),
            headers={"content-type": "text/event-stream"},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelUnavailableError):
        asyncio.run(_collect_events(model))
    assert calls == 1


def test_clean_eof_without_done_is_incomplete_and_not_manufactured_as_success():
    calls = 0

    def respond(_request):
        nonlocal calls
        calls += 1
        payload = f"data: {json.dumps(_chunk(delta={'content': 'partial'}))}\n\n"
        return httpx.Response(200, content=payload, headers={"content-type": "text/event-stream"})

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    with pytest.raises(ModelUnavailableError, match="ended before completion"):
        asyncio.run(_collect(model))
    assert calls == 1


def test_stream_retry_attempts_share_one_remaining_deadline(monkeypatch):
    from backend.app.agents.providers import MAX_PROVIDER_RETRY_SECONDS

    clock = [0.0]
    timeouts = []
    delays = []

    def monotonic():
        return clock[0]

    async def sleep(delay):
        delays.append(delay)
        clock[0] += delay

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        timeout_seconds=30,
        transport=httpx.MockTransport(lambda _request: httpx.Response(500)),
    )
    attempts = 0

    async def failed_stream(*, messages, tools, timeout_seconds, deadline=None):
        nonlocal attempts
        attempts += 1
        timeouts.append(timeout_seconds)
        if attempts == 1:
            raise ModelUnavailableError(retry_after_seconds=1.0, retryable=True)
        clock[0] += timeout_seconds
        raise ModelUnavailableError(retry_after_seconds=0.0, retryable=True)
        yield  # Make this an async generator for the production interface.

    monkeypatch.setattr("backend.app.agents.providers.time.monotonic", monotonic)
    monkeypatch.setattr("backend.app.agents.providers.asyncio.sleep", sleep)
    monkeypatch.setattr(model, "_generate_stream_once", failed_stream)

    with pytest.raises(ModelUnavailableError):
        asyncio.run(_collect_events(model))

    assert attempts == 2
    assert timeouts == [30, MAX_PROVIDER_RETRY_SECONDS - 1]
    assert delays == [1.0]
    assert clock[0] == MAX_PROVIDER_RETRY_SECONDS
