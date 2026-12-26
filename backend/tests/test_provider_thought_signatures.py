import asyncio
import json

import httpx
import pytest

from backend.app.agents.providers import (
    ModelToolCallError,
    OpenAICompatibleModel,
    _openai_messages,
)
from backend.app.agents.state import AgentMessage, AgentToolCall

SIGNATURE = "opaque+signature/unchanged=="


def _model_response(message):
    def respond(_request):
        return httpx.Response(
            200, json={"choices": [{"message": message, "finish_reason": "tool_calls"}]}
        )

    return OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )


def _call(call_id, name, arguments="{}", signature=None):
    result = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }
    if signature is not None:
        result["extra_content"] = {"google": {"thought_signature": signature}}
    return result


def _stream_model(chunks):
    data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"

    def respond(_request):
        return httpx.Response(200, content=data, headers={"content-type": "text/event-stream"})

    return OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )


def _chunk(calls=(), finish=None):
    return {
        "choices": [
            {"delta": {"tool_calls": list(calls)} if calls else {}, "finish_reason": finish}
        ]
    }


def _stream_call(call_id=None, index=None, name=None, arguments=None, signature_marker=None):
    value = {}
    if call_id is not None:
        value["id"] = call_id
    if index is not None:
        value["index"] = index
    function = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    value["function"] = function
    if signature_marker is not None:
        value["extra_content"] = {"google": {"thought_signature": signature_marker}}
    return value


async def _collect(model):
    events = [event async for event in model.generate_stream(messages=[], tools=[])]
    return events[-1].turn


def test_nonstream_signature_round_trips_in_exact_google_location():
    model = _model_response(
        {"content": None, "tool_calls": [_call("c1", "view_cart", signature=SIGNATURE)]}
    )
    turn = asyncio.run(model.generate(messages=[], tools=[]))
    call = turn.tool_calls[0]
    assert call.arguments == {}
    assert call.provider_metadata == {"google_thought_signature": SIGNATURE}
    message = AgentMessage(role="assistant", tool_calls=[call])
    serialized = _openai_messages([message])[0]
    assert serialized["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": SIGNATURE}
    }
    assert "thought_signature" not in serialized["tool_calls"][0]["function"]["arguments"]


def test_stream_signature_in_first_chunk_survives_fragmented_arguments_and_stop():
    model = _stream_model(
        [
            _chunk([_stream_call("c1", 0, "get_menu", '{"restaurant_id":', SIGNATURE)]),
            _chunk([_stream_call(index=0, arguments='"R1"}')]),
            _chunk(finish="stop"),
        ]
    )
    turn = asyncio.run(_collect(model))
    assert turn.finish_reason == "tool_calls"
    assert turn.tool_calls[0].arguments == {"restaurant_id": "R1"}
    assert turn.tool_calls[0].provider_metadata == {"google_thought_signature": SIGNATURE}


def test_stream_signature_arriving_in_later_fragment_is_preserved():
    model = _stream_model(
        [
            _chunk([_stream_call("c1", 0, "view_cart", "{}")]),
            _chunk([_stream_call(index=0, signature_marker=SIGNATURE)]),
            _chunk(finish="stop"),
        ]
    )
    turn = asyncio.run(_collect(model))
    assert turn.tool_calls[0].provider_metadata == {"google_thought_signature": SIGNATURE}


def test_multiple_calls_keep_only_their_own_signatures():
    model = _model_response(
        {
            "content": None,
            "tool_calls": [
                _call("a", "view_cart", signature=SIGNATURE),
                _call("b", "track_order", '{"order_id":"O1"}'),
            ],
        }
    )
    turn = asyncio.run(model.generate(messages=[], tools=[]))
    assert [call.provider_metadata for call in turn.tool_calls] == [
        {"google_thought_signature": SIGNATURE},
        None,
    ]
    serialized = _openai_messages([AgentMessage(role="assistant", tool_calls=turn.tool_calls)])[0]
    assert serialized["tool_calls"][1].get("extra_content") is None


def test_missing_signature_is_optional():
    turn = asyncio.run(
        _model_response({"content": None, "tool_calls": [_call("c1", "view_cart")]}).generate(
            messages=[], tools=[]
        )
    )
    assert turn.tool_calls[0].provider_metadata is None


@pytest.mark.parametrize(
    "extra",
    [
        "bad",
        {"google": "bad"},
        {"google": {"thought_signature": 12}},
        {"google": {"thought_signature": ""}},
    ],
)
def test_malformed_signature_metadata_fails_closed(extra):
    item = _call("c1", "view_cart")
    item["extra_content"] = extra
    with pytest.raises(ModelToolCallError):
        asyncio.run(
            _model_response({"content": None, "tool_calls": [item]}).generate(messages=[], tools=[])
        )


def test_stream_rejects_conflicting_signatures_for_same_call():
    model = _stream_model(
        [
            _chunk([_stream_call("c1", 0, "view_cart", "{}", SIGNATURE)]),
            _chunk([_stream_call(index=0, signature_marker="different")]),
        ]
    )
    with pytest.raises(ModelToolCallError):
        asyncio.run(_collect(model))


def test_signature_is_not_added_to_tool_arguments_or_public_trace_shapes():
    call = AgentToolCall(
        id="c1",
        name="view_cart",
        arguments={},
        provider_metadata={"google_thought_signature": SIGNATURE},
    )
    assert call.arguments == {}
    assert "provider_metadata" not in call.arguments


def test_next_http_request_echoes_signature_without_mixing_it_into_arguments():
    received = {}

    def respond(request):
        received.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Done"}, "finish_reason": "stop"}]},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    messages = [
        AgentMessage(
            role="assistant",
            tool_calls=[
                AgentToolCall(
                    id="call-1",
                    name="view_cart",
                    arguments={},
                    provider_metadata={"google_thought_signature": SIGNATURE},
                )
            ],
        ),
        AgentMessage(role="tool", tool_call_id="call-1", name="view_cart", content='{"ok":true}'),
    ]
    asyncio.run(model.generate(messages=messages, tools=[]))

    sent_call = received["messages"][0]["tool_calls"][0]
    assert sent_call["extra_content"] == {"google": {"thought_signature": SIGNATURE}}
    assert sent_call["function"]["arguments"] == "{}"
    assert SIGNATURE not in sent_call["function"]["arguments"]
