import asyncio
import json

import httpx

from backend.app.agents.graph import AgentGraphDependencies
from backend.app.agents.policies import validate_tool_arguments
from backend.app.agents.providers import OpenAICompatibleModel, ScriptedModel
from backend.app.mcp_server.server import build_mcp_server
from backend.app.services.genie_mcp_client import ToolDefinition


def test_model_visible_search_schema_matches_official_mcp_schema_and_wire_schema():
    async def discover():
        return next(
            tool
            for tool in await build_mcp_server().list_tools()
            if tool.name == "search_restaurants"
        )

    official = asyncio.run(discover())
    tool_definition = ToolDefinition(
        name=official.name,
        description=official.description,
        input_schema=official.input_schema,
        output_schema=official.output_schema,
    )
    deps = AgentGraphDependencies(
        model=ScriptedModel(),
        gateway=object(),
        tools_by_name={"search_restaurants": tool_definition},
    )
    visible = next(spec for spec in deps.model_tool_specs() if spec.name == "search_restaurants")

    assert visible.input_schema == official.input_schema
    assert visible.description == official.description
    assert "max_price_band" in visible.input_schema["properties"]
    assert visible.input_schema["properties"]["max_price_band"]["anyOf"][0] == {
        "ge": 1,
        "le": 4,
        "type": "integer",
    }

    captured = {}

    def respond(request):
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "done"}, "finish_reason": "stop"}]},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )
    asyncio.run(model.generate(messages=[], tools=[visible]))
    provider_schema = captured["tools"][0]["function"]["parameters"]
    assert provider_schema == official.input_schema


def test_budget_search_uses_only_supported_price_band_and_rejects_unknown_fields():
    async def discover():
        return next(
            tool
            for tool in await build_mcp_server().list_tools()
            if tool.name == "search_restaurants"
        )

    official = asyncio.run(discover())
    tools = {
        "search_restaurants": ToolDefinition(
            name=official.name,
            description=official.description,
            input_schema=official.input_schema,
        )
    }

    # A qualitative low-price preference can use the documented 1-4 category.
    assert validate_tool_arguments("search_restaurants", {"max_price_band": 2}, tools) is None
    # Rupee amounts and speculative aliases are not part of the search contract.
    assert (
        validate_tool_arguments("search_restaurants", {"budget": 500}, tools)
        == "INVALID_TOOL_ARGUMENTS"
    )
    assert (
        validate_tool_arguments("search_restaurants", {"budget_paise": 50_000}, tools)
        == "INVALID_TOOL_ARGUMENTS"
    )


def test_search_instructions_explain_rupee_budget_boundary():
    from backend.app.agents.prompts import SYSTEM_PROMPT

    assert "never invent a conversion" in SYSTEM_PROMPT
    assert "max_price_band" in SYSTEM_PROMPT
    assert "no direct restaurant-search parameter" in SYSTEM_PROMPT
